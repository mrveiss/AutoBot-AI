# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Root conftest for autobot-slm-backend tests.

Stubs heavy dependencies in sys.modules before pytest imports any api/*
submodule.  The core problem: importing api/__init__.py runs all router
registrations which trigger config.Settings() (reads /etc/autobot/db-credentials.env,
inaccessible in dev) and FastAPI response-model validation against MagicMock
Pydantic types (raised at decoration time, not runtime).

Strategy: pre-populate sys.modules['api'] with a hollow module whose __path__
points to the real api/ directory.  Python's import machinery finds the hollow
module in sys.modules, skips api/__init__.py entirely, and still locates
submodules (api/nodes_execution_test.py, api/code_source_test.py) by searching
__path__.  Each test file then manages its own fine-grained stubs.

The external-dependency stubs (config, models, services, etc.) are still
needed for modules that those test files import directly.

Issue: #3499
"""

import ast
import importlib

# #19878: the class every module stub is built from; loaded by path (`tests/` is not a package root).
import importlib.util as _ilu  # noqa: E402
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

_ms_spec = _ilu.spec_from_file_location("_slm_module_stub", Path(__file__).parent / "tests" / "_module_stub.py")
_ms_mod = _ilu.module_from_spec(_ms_spec)
_ms_spec.loader.exec_module(_ms_mod)
sys.modules["_slm_module_stub"] = _ms_mod
ModuleStub = _ms_mod.ModuleStub

# ---------------------------------------------------------------------------
# Hollow api package — prevents api/__init__.py from executing
# ---------------------------------------------------------------------------
_SLM_ROOT = Path(__file__).resolve().parent

#: Every stub THIS file puts in ``sys.modules`` goes in through ``_LIFETIME.install`` so the manager can take it
#: back out (#16069). Loaded by path: this directory is not on ``sys.path`` when pytest configures.
_lt_spec = _ilu.spec_from_file_location("_slm_stub_lifetime", _SLM_ROOT / "_slm_stub_lifetime.py")
_lt_mod = _ilu.module_from_spec(_lt_spec)
sys.modules.setdefault("_slm_stub_lifetime", _lt_mod)
_lt_spec.loader.exec_module(_lt_mod)
_LIFETIME = _lt_mod.StubLifetime(_SLM_ROOT)

_API_DIR = str(Path(__file__).parent / "api")

_api_mod = types.ModuleType("api")
_api_mod.__path__ = [_API_DIR]  # type: ignore[assignment]
_api_mod.__package__ = "api"
_api_mod.__spec__ = None  # type: ignore[assignment]
# #23021: a foreign config/models (a backend package imported first) must fail loudly, not be stubbed over.
for _root in ("config", "models"):
    _LIFETIME.claim(_root)
_api_was_absent = _LIFETIME.claim("api")
if _api_was_absent:
    _LIFETIME.install("api", _api_mod)

# ---------------------------------------------------------------------------
# Warning modules the xdist controller must still be able to import (#13312)
# ---------------------------------------------------------------------------
# pytest-xdist rebuilds every worker warning in the CONTROLLER process by
# importing the warning class's module
# (xdist.workermanage.unserialize_warning_message).  The controller loads this
# conftest too, so the stubs above make ``sqlalchemy`` a non-package there and
# ``import sqlalchemy.exc`` — home of SAWarning — raises ModuleNotFoundError.
# xdist has no guard for that: the node goes down and the whole session ends in
# an INTERNALERROR, losing every result.
#
# Whether it fires is pure scheduling luck (``--dist loadscope`` hands scopes to
# whichever worker is free), which is why it stayed latent until the code-sync
# tests stopped spending ~780s on dead health-poll wait and changed the
# distribution.  Keep the REAL warning module in sys.modules so the import
# resolves, while the stub still shadows the package for the tests.
#
# This is a whitelist of exactly one: any other warning module under a stubbed
# package — ``sqlalchemy.orm.exc`` is the obvious next one — still raises the
# identical ModuleNotFoundError in the controller.  Add it here when a worker
# starts emitting from it rather than rediscovering the INTERNALERROR.
_REAL_WARNING_MODULES = ("sqlalchemy.exc",)


def _import_real_module(name: str):
    """Import *name* for real, leaving the surrounding stub tree untouched."""
    root = name.split(".")[0]
    saved = {m: mod for m, mod in sys.modules.items() if m == root or m.startswith(f"{root}.")}
    for stale in saved:
        del sys.modules[stale]
    try:
        return importlib.import_module(name)
    except Exception:
        # Deliberately broad: this runs at conftest import, so anything escaping
        # here (a C-extension load failure, a version guard, an env assertion)
        # takes the entire session down — strictly worse than skipping the
        # preload and leaving the original xdist crash possible.
        return None
    finally:
        for m in [m for m in sys.modules if m == root or m.startswith(f"{root}.")]:
            del sys.modules[m]
        sys.modules.update(saved)


def _preserve_real_warning_modules() -> None:
    """Re-register the real warning modules on top of the stubbed parents."""
    for name in _REAL_WARNING_MODULES:
        real = _import_real_module(name)
        if real is None:
            continue
        sys.modules[name] = real
        # Bind onto the stub parent too: ``from sqlalchemy.exc import X`` reads
        # sys.modules while ``patch("sqlalchemy.exc.X")`` resolves via
        # getattr(sys.modules["sqlalchemy"], "exc").  Without this the two see
        # different objects — the divergence _stub()'s own docstring (#9780)
        # exists to prevent.
        parent, _, child = name.rpartition(".")
        if parent in sys.modules:
            setattr(sys.modules[parent], child, real)


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _stub(name: str) -> MagicMock:
    """Return (or create) a MagicMock stub for *name* in sys.modules.

    Also binds the stub onto its parent package stub as an attribute so the two
    ways of reaching a submodule converge on the SAME object (#9780):

    - ``from services.encryption import encrypt_data`` reads
      ``sys.modules["services.encryption"]``.
    - ``unittest.mock.patch("services.encryption.encrypt_data")`` resolves the
      target via ``getattr(sys.modules["services"], "encryption")``.

    Without the parent binding the latter auto-creates a *different* child mock,
    so ``patch("services.encryption.x")`` silently patches an object the code
    under test never reads (a false-green / confusing-failure trap). Use
    ``patch.object(sys.modules["services.encryption"], ...)`` if you must target
    a stubbed submodule on an older conftest.
    """
    if name not in sys.modules:
        # unsafe=True: module stubs must expose arbitrary names, including
        # ones starting with `assert` (e.g. services.fleet_sync_guard.
        # assert_no_running_sync) which safe mocks block as typo-protection
        # and turn into collection-time ImportError (#10023).
        mod = ModuleStub(unsafe=True)
        mod.__name__ = name
        mod.__package__ = name.split(".")[0]
        mod.__spec__ = None
        _LIFETIME.install(name, mod)  # #16069: so it can be taken back out
    mod = sys.modules[name]
    parent_name, _, child = name.rpartition(".")
    if parent_name and parent_name in sys.modules:
        setattr(sys.modules[parent_name], child, mod)
    return mod  # type: ignore[return-value]


# ── config ───────────────────────────────────────────────────────────────────
# Settings() reads /etc/autobot/db-credentials.env at instantiation.
# ModuleStub: monkeypatch undo of raising=False delattr()s, which a bare MagicMock keeps as "deleted" (#19878).
_stub("config").settings = ModuleStub()

# ── sqlalchemy ────────────────────────────────────────────────────────────────
for _m in [
    "sqlalchemy",
    "sqlalchemy.ext",
    "sqlalchemy.ext.asyncio",
    "sqlalchemy.orm",
]:
    _stub(_m)

_preserve_real_warning_modules()

# ── models ────────────────────────────────────────────────────────────────────
# Both the parent package and each submodule must be in sys.modules so that
# "from models.database import Foo" resolves without hitting the real package.
for _m in [
    "models",
    "models.database",
    "models.schemas",
    "models.self_model",  # #22277: Core tables; api/self_model.py and the store read it
    "models.slm_vault_secret",  # #22630: slm_vault.py imports it at module scope
]:
    _stub(_m)

# #16025: role_registry.seed_default_roles() now filters each DEFAULT_ROLES
# entry through `Role.__table__.columns` before writing it. `__table__` is a
# dunder-shaped name Mock's __getattr__ refuses to auto-vivify (it raises
# AttributeError rather than fake a magic method it does not implement), so
# a bare MagicMock cannot even reach that attribute, let alone stand in for
# it. Set `__table__` directly -- a plain attribute assignment, not a nested
# get-then-set through the Mock -- to a real object carrying the real Role
# model's column names, so the filter is exercised against something that
# behaves like the real table would. Registered under sys.modules (not just
# a local variable) so test_role_registry.py's own, separately-built Role
# stub -- it evicts this whole models.database stub and builds a fresh one,
# see its module docstring -- can reuse the same column set instead of a
# second literal that can drift from this one.
_role_columns_mod = types.ModuleType("_role_cols")
_role_columns_mod.COLUMNS = frozenset(
    {
        "id",
        "name",
        "display_name",
        "sync_type",
        "source_paths",
        "target_path",
        "systemd_service",
        "auto_restart",
        "health_check_port",
        "health_check_path",
        "pre_sync_cmd",
        "post_sync_cmd",
        "required",
        "degraded_without",
        "ansible_playbook",
        "created_at",
        "updated_at",
    }
)
sys.modules["_role_cols"] = _role_columns_mod
sys.modules["models.database"].Role.__table__ = types.SimpleNamespace(columns=_role_columns_mod.COLUMNS)

# Real-loaded model schemas (#13139, #16281, #15495) live in `testkit/slm_real_models.py`
# (#21026: split out for the 600-line cap); loaded by path, this dir is not on sys.path.
_rm_spec = _ilu.spec_from_file_location("_slm_real_models", _SLM_ROOT / "testkit" / "slm_real_models.py")
_rm_mod = _ilu.module_from_spec(_rm_spec)
_rm_spec.loader.exec_module(_rm_mod)
_rm_mod.load_real_model_schemas()
del _rm_spec, _rm_mod

# ── services ──────────────────────────────────────────────────────────────────
# The services.* modules api/code_sync.py and api/setup_wizard.py import are
# AST-derived from their sources (#11575, #11794) — a hand-maintained list rots
# the moment either module gains a new `from services.X import ...` (exactly
# how #11481 broke, and the same anti-pattern behind the #11461 schema-list
# rot).  Pattern mirrors the schema-name derivation in
# tests/api/test_collect_outdated_node_ids.py.  Both files are stubbed because
# their test modules (tests/api/*, api/setup_wizard_sanitize_test.py,
# tests/api/test_setup_wizard_node_roles.py) import them at collection time.
_CODE_SYNC_SERVICE_MODULES: frozenset = frozenset()
for _src in ("code_sync.py", "setup_wizard.py"):
    _src_ast = ast.parse((Path(__file__).parent / "api" / _src).read_text(encoding="utf-8"))
    _CODE_SYNC_SERVICE_MODULES |= {
        _node.module
        for _node in ast.walk(_src_ast)
        if isinstance(_node, ast.ImportFrom) and _node.module and _node.module.startswith("services.")
    } | {
        _alias.name
        for _node in ast.walk(_src_ast)
        if isinstance(_node, ast.Import)
        for _alias in _node.names
        if _alias.name.startswith("services.")
    }
del _src_ast

# services.* modules NOT imported by code_sync.py but stubbed for other api/*
# modules under test.  These have their own consumers and are not exposed to
# the code_sync rot source above.
_EXTRA_SERVICE_MODULES = (
    "services.blue_green",
    "services.code_status",
    "services.deployment",
    "services.encryption",
    "services.reconciler",
    "services.replication",
    "services.replication_jobs",
    "services.role_registry",
    "services.service_categorizer",
    "services.service_orchestrator",
    "services.service_restart",
    "services.tls_credentials",
    "services.vnc_credentials",
    # #16310: api/full_tree_drift.py imports this at module scope, and
    # api/code_sync.py imports api/full_tree_drift.py at module scope and
    # nests its router (#17586) -- so every test collecting
    # api.code_sync needs services.full_tree_drift resolvable, even though the
    # AST scan above (which only reads code_sync.py/setup_wizard.py directly)
    # never sees it. Its own real coroutines are exercised by
    # tests/services/full_tree_drift_test.py's self-contained real-load
    # (#16310 review round 10: moved out of services/ itself, see that
    # file's module docstring), not here.
    "services.full_tree_drift",
    # #22277: reconciler.py and api/self_model.py import it at module scope; its own
    # test real-loads it by path, and its pure decisions are self_model_reconcile.
    "services.self_model_store",
)

# #16722: the parent is a hollow package over the real directory, not a MagicMock.
# In importlib mode pytest imports a test module's parent first and re-imports it
# from disk when the object in sys.modules has no __path__
# (_pytest.pathlib._import_module_using_spec), so a bare MagicMock let collecting
# ANY test under services/ run the real services/__init__.py over it, and the
# leak guard blamed whichever such test came first. A MagicMock given a __path__
# is no better: it invents attributes, so Package.setup read a mock
# pytest_plugins and `from services import x` bound a mock instead of the real
# submodule. A hollow package -- the shape tests/services/conftest.py already
# uses -- invents nothing: stubbed children are bound onto it below, and every
# other submodule imports from its real file.
if _LIFETIME.claim("services"):
    _services_pkg = types.ModuleType("services")
    _services_pkg.__path__ = [str(Path(__file__).parent / "services")]
    _services_pkg.__package__ = "services"
    _services_pkg.__spec__ = None
    _LIFETIME.install("services", _services_pkg)  # #16069: not via _stub(), install it through the manager

# Each child stub binds onto the parent as it is created (see _stub docstring).
for _m in sorted(_CODE_SYNC_SERVICE_MODULES | set(_EXTRA_SERVICE_MODULES)):
    _stub(_m)

# #22277: every binding the API and the heartbeat path await needs an AsyncMock; a plain MagicMock child is
# not awaitable. The inventory ack is a response field, so it resolves to None (nothing acknowledged).
_AWAITED = "apply_heartbeat_extra_data apply_observations revision sweep_stale load_rows load_page"
for _awaited in _AWAITED.split():
    setattr(sys.modules["services.self_model_store"], _awaited, AsyncMock())
sys.modules["services.self_model_store"].acknowledged_inventory_hash = AsyncMock(return_value=None)

# #16712/#16722 (#17133 review): pytest.ini's --import-mode=importlib collects a
# services/*_test.py file as the dotted module services.<name>, and
# _pytest.python.Package.setup() reads the parent's xunit-style
# setUpModule/setup_module/tearDownModule/teardown_module and pytest_plugins.
# The earlier MagicMock-based stub needed those pinned to None/() by hand,
# because a MagicMock invents every attribute it is asked for instead of
# leaving them absent. The hollow types.ModuleType above has neither problem:
# it genuinely lacks them, exactly like the real (nearly empty)
# services/__init__.py, so pytest reads "not defined" on its own. Assigning
# them here would UNDO that -- #17133 CI caught exactly this, via
# tests/test_services_stub_is_a_package_16722.py asserting the stub carries
# no invented pytest_plugins.

# ── services.* modules that must be REAL, not stubs ──────────────────────────
# ``services`` itself is a hollow package, not the real one (#16722) — each of
# these is loaded from its file spec up front and re-bound onto
# the parent stub so ``patch("services.x.Y")`` resolves to the same object.
#
# Each entry earns its place by a failure that a MagicMock made invisible:
#
#   ssh_utils          #11793 — ``_ssh_key_usable()`` is a gate, and a MagicMock
#                      is truthy, so every migrated ssh build site silently
#                      re-added ``-i <key>``.
#   deploy_artifacts   #14231 — pure data, and a MagicMock iterates as EMPTY, so
#                      every ``for pattern in HOST_STATE_EXCLUDES`` loop ran zero
#                      times and the rsync chokepoint's protections vanished
#                      under test while looking perfectly healthy.
#   inventory_builder  #14307 — same emptiness, one layer up: a group set that
#                      iterates as empty is indistinguishable from the inventory
#                      bug being present. Its co-located test passed only when
#                      ``tests/services/conftest.py`` happened to be collected
#                      first in the same shard, which pytest-split decides.
#   a2a_card_fetcher   #14307 — co-located test, same shard-order dependency.
#   hf_token_validator #14307 — ditto.
#   service_extra_data #14307 — ditto; pure data, so the emptiness failure mode
#                      is deploy_artifacts' verbatim.
#   provision_progress #14856 — ``is_stale()`` is a guard, and a MagicMock is
#                      truthy: under a stub, every "running" provision state
#                      would look stale, silently turning "override an
#                      abandoned run" into "always override", which is
#                      exactly the regression the counterweight test exists
#                      to catch. Needs ``ansible_utils`` (also real-loaded,
#                      above) for ``_extract_failure_summary``.
#   journal_fetch      #15620 — ``fetch_service_journal()`` is awaited by
#                      ``api/services.py``, and a bare MagicMock is not
#                      awaitable. It also exports ``JournalFetchTimeout``,
#                      which that module names in an ``except`` clause — and
#                      ``except <MagicMock>`` raises TypeError rather than
#                      catching, so the stub would turn the very distinction
#                      this module exists to draw back into a crash.
#   process_divergence #15323 — ``compute_process_divergence()`` is awaited by
#                      ``api/code_sync.py``; a bare MagicMock is not
#                      awaitable, and this module's whole job is to never
#                      collapse "cannot tell" into "healthy" — a stub cannot
#                      exercise that guarantee.
#
# All of them are dependency-light (stdlib plus at most yaml/httpx/autobot_shared),
# which is the bar for being loadable here at all. Not a count: the list has
# outgrown "eight" twice already (#15462), and a stale number reads as a rule.
import importlib.util as _importlib_util  # noqa: E402

# #16281: the SLM's top-level status vocabulary (#15495), loaded by path. On
# pytest.ini's pythonpath `autobot_shared/` itself is a root, so a bare
# `import status_enums` finds autobot_shared/status_enums.py -- a different
# module with no NodeStatus. Production resolves the SLM's own; so does the suite.
# service_status (#16019) is not on the suite's path at all (#20796).
for _top in ("status_enums", "service_status"):
    _top_spec = _importlib_util.spec_from_file_location(_top, Path(__file__).parent / f"{_top}.py")
    sys.modules[_top] = _importlib_util.module_from_spec(_top_spec)
    _top_spec.loader.exec_module(sys.modules[_top])

_REAL_SERVICE_MODULES = (
    # #22211: code_sync's update paths run through it; a MagicMock here cannot be awaited.
    "pending_role_resume",
    "pending_role_provisioning",
    "ssh_utils",
    "deploy_artifacts",
    "ansible_extra_vars",  # #19005: inventory_builder imports it, so it loads first
    "inventory_files",  # #22262: inventory_builder re-exports its write_temp_* helpers, so it loads first
    "inventory_builder",
    "a2a_card_fetcher",
    "hf_token_validator",
    "service_extra_data",
    "ansible_utils",
    "provision_progress",
    "process_divergence",
    "unit_names",  # #18359: stdlib-only validators; journal_fetch imports it
    "journal_fetch",
    # #15462: has a co-located test that imports it, so it must be real-loaded
    # here or it resolves to a MagicMock depending on shard order
    # (tests/test_real_service_modules_14307.py enforces this).
    "frontend_bundle_health",
    # #15462: build/publish logic extracted out of api/code_sync.py (grandfathered
    # line-count ceiling, #14236) into this module; its own tests import it
    # directly and need the real coroutines, not MagicMocks.
    "slm_frontend_build",
    # #16040: the permission decision, including API-key authority. It is pure
    # (stdlib + autobot_shared), so its co-located test exercises the real
    # decision without importing services/auth.py.
    "api_key_authority",
    # #16294: the key allow-list (a route walk) and the key-request audit writer.
    # services/auth.py imports both at load time, and the route-level key tests
    # load services/auth.py for real (tests/api/_real_auth_import.py).
    "api_key_routes",
    "api_key_audit",
    # #16281: its co-located test drives the real publish/retract logic.
    "node_gpu",
    # #16712: reconciler.py imports this at module scope; its co-located test
    # drives the real read/write/clear logic, not MagicMocks.
    "service_remediation_tracker",
    # #15495: the pure hardware-capability -> LLM tier-set mapping and the
    # node capability-profile store, both added with co-located tests that
    # import them directly. Without a real load they resolve to MagicMocks
    # depending on shard order, so `recommend_tier_set` would return a Mock
    # that is truthy and iterates empty -- a silently wrong tier set rather
    # than an error (the #14307 reasoning this list exists for).
    "capability_tiers",
    "node_capability",
    # #19125: the SLM's JWKS token verifier; its co-located admin-family test
    # imports it directly and must exercise the real claim normalisation.
    "jwks_verifier",
    # #19318: its co-located test imports it, so it must be real-loaded, not a MagicMock.
    "admin_seed_password",
    # #20214: the code rollback services; each has a co-located test that imports
    # it. Order is dependency order: rollback_target first (commits and
    # migrations import is_full_sha from it), code_rollback last.
    "rollback_target",
    "rollback_commits",
    "rollback_migrations",
    "code_rollback",
    # #21334: the one decision between an operational failure and a programming error, and the stage/job
    # failure write. api/code_sync.py imports it, so the AST-derived stubs above would otherwise make it a
    # MagicMock: the helper then re-raises nothing and the write is a no-op, and the unit tests of
    # _collect_outdated_node_ids (tests/api/test_collect_outdated_node_ids.py, the Co-located Smoke job)
    # would assert against a stub.
    "collection_errors",
    # #17421: api/code_sync.py binds `record_backend_start` from it at import and awaits it on every restart chain
    # (a MagicMock stub cannot be awaited). It imports secrets_store_snapshot (BACKEND_DATA_DIR), so that loads first.
    "secrets_store_snapshot",
    "sync_restart",
    # #22277: the pure self-model reconcile; its co-located test imports it directly.
    "self_model_reconcile",
    "slm_locale_inputs",  # #22744: code_sync awaits it in the self-sync path; its test imports it
)

# The placeholder a failed real-load falls back to (#15563). Loaded by path for
# the same reason the modules below are: `autobot-slm-backend` is deliberately
# NOT on pytest.ini's `pythonpath` (#13084 — `api`/`services`/`models` collide
# with autobot-backend), so there is no import that reaches it. Kept in its own
# file rather than inline here so the contract test can exercise the SAME object
# without re-executing this conftest's global stub installation.
_placeholder_path = Path(__file__).parent / "tests" / "realload_placeholder.py"
if not _placeholder_path.is_file():
    raise RuntimeError("conftest: tests/realload_placeholder.py is named here but does not exist")
_ph_spec = _importlib_util.spec_from_file_location("_realload_placeholder", _placeholder_path)
_ph_mod = _importlib_util.module_from_spec(_ph_spec)
_ph_spec.loader.exec_module(_ph_mod)
_unavailable_module = _ph_mod.unavailable_module

for _name in _REAL_SERVICE_MODULES:
    _path = Path(__file__).parent / "services" / f"{_name}.py"
    if not _path.is_file():
        raise RuntimeError(f"conftest: services/{_name}.py is named here but does not exist")
    _spec = _importlib_util.spec_from_file_location(f"services.{_name}", _path)
    _mod = _importlib_util.module_from_spec(_spec)
    sys.modules[f"services.{_name}"] = _mod
    try:
        _spec.loader.exec_module(_mod)
    except ImportError as _exc:
        # A third-party dependency this module needs is absent here (#14326).
        # Bind a placeholder that raises ImportError naming BOTH this module and
        # that dependency on any attribute access.
        #
        # Not a MagicMock (#14307): it is truthy and iterates empty, so a missing
        # dependency becomes a silently wrong result instead of an error.
        #
        # Not a deletion either (#15563). Deleting the name does NOT produce the
        # "plain ImportError naming it" this comment used to promise: `services`
        # is itself a MagicMock(unsafe=True) for most of the suite and fabricates
        # the attribute on demand, so `patch("services.x.y")` and
        # `getattr(services, "x")` hand back an auto-created mock — the #14307
        # trap again. Where the parent has been swapped for a real-path package
        # (tests/services/conftest.py) the deletion degrades instead into
        # "module 'services' has no attribute 'x'. Did you mean: 'x_test'?",
        # which names the stub package and points at the co-located test file
        # rather than at the missing dependency; two separate investigations read
        # that hint and filed the wrong cause.
        #
        # The placeholder keeps the original tolerance: only a test that actually
        # touches the module fails, and it fails naming the dependency, while
        # unrelated tests in the same directory still run. Eager real-loading
        # otherwise imposes every listed module's dependencies on every
        # environment that loads this conftest — the deliberately-minimal
        # migration gate hit exactly that, first with `yaml` (inventory_builder)
        # and then `aiohttp` (a2a_card_fetcher), taking down tests unrelated to
        # either.
        _mod = _unavailable_module(f"services.{_name}", _exc)
        sys.modules[f"services.{_name}"] = _mod
        print(f"conftest: services.{_name} not real-loaded ({_exc}) — bound as an unavailable-module placeholder")
    # Bound for BOTH paths: the placeholder has to be reachable through the
    # parent, or the MagicMock parent fabricates a child mock over it.
    setattr(sys.modules["services"], _name, _mod)

# ── python-multipart ─────────────────────────────────────────────────────────
# FastAPI's ensure_multipart_is_installed() is called when any route uses
# UploadFile or Form parameters.  It checks for python_multipart.__version__
# at route-registration time (import time for the router module).  Stub it
# so that code_source_test.py can import code_source.py without the package
# being installed in the dev environment.  Issue: #3525
#
# #15531: probe for the real package FIRST. This stub carries only
# ``__version__``/``__all__`` — it has no ``.multipart`` submodule — so
# inserting it where the real ``python_multipart`` IS installed shadows the
# working package for the whole session and breaks starlette's
# ``from python_multipart.multipart import parse_options_header``. ``setdefault``
# does not protect against that: nothing has imported the real package this
# early, so the key is absent and the crippled stub always won. Only the import
# probe can tell "absent" from "not yet imported".
try:
    import python_multipart as _real_python_multipart  # noqa: F401
except Exception:  # noqa: BLE001 — any import failure means "genuinely absent"
    _pm_mod = types.ModuleType("python_multipart")
    # High sentinel version, immune to future FastAPI threshold bumps.
    _pm_mod.__version__ = "9.9.99"  # type: ignore[attr-defined]
    # Legacy `multipart` shim re-exports `from python_multipart import __all__` (#10023).
    _pm_mod.__all__ = []  # type: ignore[attr-defined]
    sys.modules.setdefault("python_multipart", _pm_mod)
# ── user_management ───────────────────────────────────────────────────────────
# #22630: the parents are real packages over their dirs, not MagicMocks (pytest reads `pytest_plugins` off them).
for _m in ("user_management", "user_management.services"):
    if _LIFETIME.claim(_m):  # a foreign package under the name fails loudly (#23021)
        _LIFETIME.install(_m, types.ModuleType(_m))
    sys.modules[_m].__path__ = [str(_SLM_ROOT.joinpath(*_m.split(".")))]
_UM_STUBS = (
    "database models models.api_key models.user schemas schemas.api_key schemas.mfa schemas.sso schemas.user services"
    " services.api_key_service services.base_service services.mfa_service services.sso_service"
    " services.organization_service services.team_service services.user_service"  # #11794: services/__init__ imports
)
for _m in ("user_management", *(f"user_management.{_c}" for _c in _UM_STUBS.split())):
    _stub(_m)
# pytest returns the package above, so services/__init__ never runs: bind its __all__ from the stubbed children.
_ums = sys.modules["user_management.services"]
_ums.BaseService, _ums.TenantContext = _ums.base_service.BaseService, _ums.base_service.TenantContext
_ums.OrganizationService, _ums.TeamService = (
    _ums.organization_service.OrganizationService,
    _ums.team_service.TeamService,
)
_ums.UserService = _ums.user_service.UserService
_vc = types.ModuleType("user_management.services.vault_client")  # real one loads aiohttp + SSOT config (#22630)
_vc.VaultClientError = type("VaultClientError", (Exception,), {})
_LIFETIME.install(_vc.__name__, _vc)

# ── stub lifetime (#16069) ───────────────────────────────────────────────────
# Held for the whole process, these stubs made a later `import sqlalchemy` (or
# models/services/user_management) return a MagicMock, green either way. The
# withdrawal logic, and why it must be a globally registered plugin rather than
# a hook in this file, live in `_slm_stub_lifetime.py`.


def pytest_configure(config) -> None:
    """Confine the stubs above to this directory (#16069).

    Loaded by path: this directory is not on ``sys.path`` when pytest configures,
    so a plain import raises and takes the session down with an INTERNALERROR.
    """
    _lt_mod.register_stub_lifetime(config, _SLM_ROOT, lifetime=_LIFETIME)
