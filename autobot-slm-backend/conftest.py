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

# #19878: the class every module stub is built from; loaded by path (`tests/` is not a package root).
import importlib.util as _ilu  # noqa: E402
import sys
from pathlib import Path

from testkit.module_stubs import StubSet  # noqa: E402

#: Every ``sys.modules`` key this file writes at import goes through it, so the session end takes them back out,
#: except ``_slm_stub_lifetime`` and ``_slm_conftest_stubs``, which ``_load_sibling`` registers outside it.
_STUBS = StubSet()


def pytest_unconfigure(config) -> None:
    """Take back every module this file installed, so none outlives the session that needed it."""
    _STUBS.restore()


_ms_mod = _STUBS.real_load("_slm_module_stub", Path(__file__).parent / "tests" / "_module_stub.py")
ModuleStub = _ms_mod.ModuleStub

_SLM_ROOT = Path(__file__).resolve().parent


def _load_sibling(name: str, path: Path):
    """Load the sibling file *path* as module *name* and return it (registered before it runs).

    Loaded by path: this directory is not on ``sys.path`` when pytest configures, so a plain import raises.
    """
    spec = _ilu.spec_from_file_location(name, path)
    mod = _ilu.module_from_spec(spec)
    sys.modules.setdefault(name, mod)
    spec.loader.exec_module(mod)
    return mod


#: The stubs ``testkit/slm_conftest_stubs.py`` installs go in through ``_LIFETIME.install`` (apart from the direct
#: writes its docstring names) so the manager can take them back out (#16069). This file's own writes are the ones
#: the comment above ``_STUBS`` describes. Loaded by path: this directory is not on ``sys.path`` at configure time.
_lt_mod = _load_sibling("_slm_stub_lifetime", _SLM_ROOT / "_slm_stub_lifetime.py")
_LIFETIME = _lt_mod.StubLifetime(_SLM_ROOT)

#: The stub machinery (the ``_stub`` helper and every stub list) lives in ``testkit/slm_conftest_stubs.py`` (#23141,
#: split out for the 600-line cap); loaded the same way, and is handed ``_LIFETIME`` (see the comment above it).
_stubs_mod = _load_sibling("_slm_conftest_stubs", _SLM_ROOT / "testkit" / "slm_conftest_stubs.py")
_stubs_mod.install_stubs_before_real_load(_LIFETIME, Path(__file__).parent, _SLM_ROOT)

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

# #16281: the SLM's top-level status vocabulary (#15495), loaded by path: the SLM
# directory is not on pytest.ini's pythonpath, so a bare `import status_enums` would
# not reach it. Production resolves the SLM's own; so does the suite.
# service_status (#16019) is not on the suite's path at all (#20796).
import os  # noqa: E402

for _top in ("status_enums", "service_status"):
    _STUBS.real_load(_top, Path(__file__).parent / f"{_top}.py")

# #22193: lets a test outside ``tests/`` import the shared stub helpers, and through them the real-ORM swap.
_STUBS.real_load("_service_stubs", Path(__file__).parent / "tests" / "_service_stubs.py")

# #16025: the manifests of this checkout, not the production default, which a dev or CI host does not have.
os.environ.setdefault("SLM_INFRA_BASE_DIR", str(_SLM_ROOT.parent / "autobot-infrastructure"))

_REAL_SERVICE_MODULES = (
    "code_tree_lock",  # #14570: ansible_utils and playbook_executor import it, so it loads first
    # #22211: code_sync's update paths run through it; a MagicMock here cannot be awaited.
    "pending_role_resume",
    "pending_role_provisioning",
    "ssh_utils",
    "node_command_rules",  # #23786: api/nodes_execution.py judges commands by it; a stub would accept all
    "deploy_artifacts",
    "ansible_extra_vars",  # #19005: inventory_builder imports it, so it loads first
    "certificate_deployment",  # #23971: its own test runs it, and api/tls.py imports it
    "certificate_renewal",  # #23965: api/tls.py tests an error against its exception class
    "inventory_files",  # #22262: inventory_builder re-exports its write_temp_* helpers, so it loads first
    "fleet_redis",  # #24030: inventory_builder imports it, so it loads first
    "inventory_builder",
    "a2a_card_fetcher",
    "hf_token_validator",
    "service_extra_data",
    "ansible_utils",
    "temp_inventory",  # #15348: playbook_executor imports it, also where a test swaps `services` for a mock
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
    "node_reachability",  # #23943: reconciler.py awaits its ping_all
    "remediation_pass",  # #14383: reconciler.py awaits its helpers; it imports the tracker above, so it loads after it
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
    "restart_outcome",  # #24021: code_sync awaits it after every restart and reads its step lines
    "restarted_resolve_jobs",  # #24021: code_sync awaits it around its own restart
    "startup_reconcile",  # #24021: its test runs the lifespan step that finishes a job our own restart interrupted
    # #22277: the pure self-model reconcile; its co-located test imports it directly.
    "self_model_reconcile",
    "slm_locale_inputs",  # #22744: code_sync awaits it in the self-sync path; its test imports it
    "role_shared_sync",  # #16562: sync_orchestrator takes its source list from it; its co-located test imports it
    "background_tasks",  # #23200: lifespan cancel-all-then-await; its co-located test awaits the real coroutines
    "backup_checksum",  # #24267: services/backup.py awaits it, a MagicMock stub cannot be awaited
    "backup_file",  # #24375: api/stateful.py and services/backup.py await it; imports backup_checksum, so after it
    "redis_save",  # #24395: services/backup.py awaits it; imports backup_file, so after it
    "redis_restore_files",  # #24367: names and shell lines only; the tests of services/redis_restore.py run the lines
    "backup_jobs",  # #24267: api/stateful.py and services/backup.py share its set; a mock would refuse every delete
    # #16025: code_sync and service_orchestrator read their unit names from the manifests at import; a MagicMock here
    # would restart nothing and look healthy. Dependency order, manifest_units last.
    "role_manifest_errors",
    "role_manifest_shape",
    "manifest_loader",
    "manifest_units",
    "node_health_status",  # #24073: role_removal_dir reads a report's time with it
    "role_removal_dir",  # #24073: a mock here would call every report fresh
    "deploy_inventory",  # #24073: deployment and blue_green import it
    "purge_playbook",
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
    try:
        _mod = _STUBS.real_load(f"services.{_name}", _path)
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
        _STUBS.install_module(f"services.{_name}", _mod)
        print(f"conftest: services.{_name} not real-loaded ({_exc}) — bound as an unavailable-module placeholder")
    # Bound for BOTH paths: the placeholder has to be reachable through the
    # parent, or the MagicMock parent fabricates a child mock over it.
    setattr(sys.modules["services"], _name, _mod)

# Stubs that go in after the real-load above (python_multipart, user_management, vault_client).
_stubs_mod.install_stubs_after_real_load(_LIFETIME, _SLM_ROOT)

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
