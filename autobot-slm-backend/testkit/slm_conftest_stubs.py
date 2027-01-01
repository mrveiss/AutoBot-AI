# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
The module stubs ``autobot-slm-backend/conftest.py`` installs at import (#23141).

Moved out of ``conftest.py`` (600/600 lines). The split commit changed no stub: not which are installed, their
order, the objects, or how they are withdrawn. A stub that went in through the ``StubLifetime`` still does,
now the one the conftest hands to each function, so ``_slm_stub_lifetime`` withdraws it (#16069); ``_role_cols``
and ``python_multipart`` are still written to ``sys.modules`` directly. The two entry points are
``install_stubs_before_real_load`` and ``install_stubs_after_real_load``; the conftest runs its real-load of
``services.*`` between them, which is where the original file did it.

Changed deliberately since the split:

- #22630: ``conftest.py`` records its own ``sys.modules`` writes (``_slm_module_stub``, ``status_enums``,
  ``service_status``, the real-loaded ``services.*`` and their placeholders) in a ``StubSet`` restored at session end.
  Not ``_slm_stub_lifetime`` and ``_slm_conftest_stubs``: ``_load_sibling`` registers those two outside it.
- #22630: ``services.self_model_store.node_ids_by_host`` is an ``AsyncMock``, and so is each public ``async def``
  of the services named in ``_AWAITED_SERVICE_MODULES``, on their stubs.
- #23199: ``models.backend_copy_tombstone`` is stubbed.
- #23200: ``models.pending_backend_copy_delete`` is stubbed, and ``conftest.py`` real-loads
  ``services.background_tasks``.
- #23171, #23540: ``testkit/slm_real_models.py`` also real-loads ``models.schemas_code_sync``,
  ``blue_green_defaults`` and ``models.schemas_blue_green``.

Loaded by path from ``conftest.py`` through ``_load_sibling``, like ``testkit/slm_real_models.py`` (#21026): the
SLM root is not on ``sys.path`` when pytest configures. The file name does not match ``python_files``
(``test_*.py`` / ``*_test.py``), and ``testkit/`` is test support the unconnected-code gate does not scan.
"""

import ast
import importlib
import importlib.util as _ilu
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

# Registered in ``sys.modules`` by conftest.py before this file is loaded (#19878).
from _slm_module_stub import ModuleStub

# ---------------------------------------------------------------------------
# Warning modules the xdist controller must still be able to import (#13312)
# ---------------------------------------------------------------------------
# pytest-xdist rebuilds every worker warning in the CONTROLLER process by
# importing the warning class's module
# (xdist.workermanage.unserialize_warning_message).  The controller loads the
# conftest too, so the stubs installed here make ``sqlalchemy`` a non-package there and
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


def _bind_to_parent(name: str) -> types.ModuleType:
    """Bind ``sys.modules[name]`` onto its parent package stub (see the ``_stub`` docstring, #9780)."""
    mod = sys.modules[name]
    parent_name, _, child = name.rpartition(".")
    if parent_name and parent_name in sys.modules:
        setattr(sys.modules[parent_name], child, mod)
    return mod


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _stub(name: str, lifetime) -> MagicMock:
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
    a stubbed submodule on an older SLM conftest.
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
        lifetime.install(name, mod)  # #16069: so it can be taken back out
    return _bind_to_parent(name)  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Hollow api package — prevents api/__init__.py from executing
# ---------------------------------------------------------------------------


def install_api_package(lifetime, conftest_dir: Path) -> None:
    """Install the hollow ``api`` package and claim ``config``/``models`` (was module-level in conftest.py)."""
    api_dir = str(conftest_dir / "api")

    api_mod = types.ModuleType("api")
    api_mod.__path__ = [api_dir]  # type: ignore[assignment]
    api_mod.__package__ = "api"
    api_mod.__spec__ = None  # type: ignore[assignment]
    # #23021: a foreign config/models (a backend package imported first) must fail loudly, not be stubbed over.
    for _root in ("config", "models"):
        lifetime.claim(_root)
    api_was_absent = lifetime.claim("api")
    if api_was_absent:
        lifetime.install("api", api_mod)


# ── config ───────────────────────────────────────────────────────────────────
# Settings() reads /etc/autobot/db-credentials.env at instantiation.
# ModuleStub: monkeypatch undo of raising=False delattr()s, which a bare MagicMock keeps as "deleted" (#19878).
def _stub_config_and_sqlalchemy(lifetime) -> None:
    _stub("config", lifetime).settings = ModuleStub()

    # ── sqlalchemy ────────────────────────────────────────────────────────────────
    for _m in [
        "sqlalchemy",
        "sqlalchemy.ext",
        "sqlalchemy.ext.asyncio",
        "sqlalchemy.orm",
    ]:
        _stub(_m, lifetime)

    _preserve_real_warning_modules()


# ── models ────────────────────────────────────────────────────────────────────
# Both the parent package and each submodule must be in sys.modules so that
# "from models.database import Foo" resolves without hitting the real package.
def _stub_models(lifetime) -> None:
    for _m in [
        "models",
        "models.database",
        "models.schemas",
        "models.self_model",  # #22277: Core tables; api/self_model.py and the store read it
        "models.slm_vault_secret",  # #22630: slm_vault.py imports it at module scope
        "models.backend_copy_tombstone",  # #23199: services/system_secrets_vault.py imports it lazily
        "models.pending_backend_copy_delete",  # #23200: services/pending_backend_copy_deletes.py imports it
    ]:
        _stub(_m, lifetime)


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
def _install_role_columns() -> None:
    """Register ``_role_cols`` and give the ``models.database`` Role stub its ``__table__``."""
    role_columns_mod = types.ModuleType("_role_cols")
    role_columns_mod.COLUMNS = frozenset(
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
    sys.modules["_role_cols"] = role_columns_mod
    sys.modules["models.database"].Role.__table__ = types.SimpleNamespace(columns=role_columns_mod.COLUMNS)


# Real-loaded model schemas (#13139, #16281, #15495) live in `testkit/slm_real_models.py`
# (#21026: split out for the 600-line cap); loaded by path, this dir is not on sys.path.
def _load_real_model_schemas(slm_root: Path) -> None:
    """Run ``testkit/slm_real_models.py``'s ``load_real_model_schemas`` (loaded by path)."""
    _rm_spec = _ilu.spec_from_file_location("_slm_real_models", slm_root / "testkit" / "slm_real_models.py")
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
def _code_sync_service_modules(conftest_dir: Path) -> frozenset:
    """The ``services.*`` modules api/code_sync.py and api/setup_wizard.py import, AST-derived (#11575, #11794)."""
    modules: frozenset = frozenset()
    for _src in ("code_sync.py", "setup_wizard.py"):
        _src_ast = ast.parse((conftest_dir / "api" / _src).read_text(encoding="utf-8"))
        modules |= {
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
    return modules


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
    "services.node_credentials",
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
def _install_services_package(lifetime, conftest_dir: Path) -> None:
    """Install the hollow ``services`` package, when nothing else holds the name."""
    if lifetime.claim("services"):
        _services_pkg = types.ModuleType("services")
        _services_pkg.__path__ = [str(conftest_dir / "services")]
        _services_pkg.__package__ = "services"
        _services_pkg.__spec__ = None
        lifetime.install("services", _services_pkg)  # #16069: not via _stub(), install it through the manager


def _stub_service_children(lifetime, conftest_dir: Path) -> None:
    """Stub every ``services.*`` child; each binds onto the parent as it is created (see _stub docstring)."""
    for _m in sorted(_code_sync_service_modules(conftest_dir) | set(_EXTRA_SERVICE_MODULES)):
        _stub(_m, lifetime)


def _make_self_model_store_awaitable() -> None:
    """Give the ``services.self_model_store`` stub its awaitable bindings."""
    # #22277: every binding the API and the heartbeat path await needs an AsyncMock; a plain MagicMock child is
    # not awaitable. The inventory ack is a response field, so it resolves to None (nothing acknowledged).
    _AWAITED = "apply_heartbeat_extra_data apply_observations revision sweep_stale load_rows load_page"
    for _awaited in _AWAITED.split():
        setattr(sys.modules["services.self_model_store"], _awaited, AsyncMock())
    sys.modules["services.self_model_store"].node_ids_by_host = AsyncMock(return_value={})  # api/self_model.py:177
    sys.modules["services.self_model_store"].acknowledged_inventory_hash = AsyncMock(return_value=None)


#: What an awaited stub binding resolves to when the caller unpacks or iterates it (a bare ``AsyncMock`` yields a
#: ``MagicMock`` that cannot be unpacked); any other awaited binding resolves to ``None``.
_AWAITED_RESULTS = {
    "compute_all_components_drift": ([], ""),
    "restart_service_list": ([], 0, 0),
    "run_ansible_service_action": (True, ""),
    "restart_single_service": {},
    "list_roles": [],
    "get_role_definitions": [],
    "seed_default_roles": 0,
    "node_ids_by_host": {},
}
#: The stubbed service modules whose awaited functions are bound from the real source (#23141): a plain
#: ``MagicMock`` child raises ``TypeError`` when awaited, so any route test without its own patch failed there.
_AWAITED_SERVICE_MODULES = ("code_status", "full_tree_drift", "role_registry", "service_restart")


def _make_service_stubs_awaitable(conftest_dir: Path) -> None:
    """Bind every ``async def`` of the real service module as an ``AsyncMock`` on its stub; sync ones stay mocks."""
    for _name in _AWAITED_SERVICE_MODULES:
        _tree = ast.parse((conftest_dir / "services" / f"{_name}.py").read_text(encoding="utf-8"))
        _stub_mod = sys.modules.get(f"services.{_name}")
        if _stub_mod is None:
            raise RuntimeError(
                f"services.{_name} is in _AWAITED_SERVICE_MODULES but no stub was installed for it: "
                "add it to _EXTRA_SERVICE_MODULES, or drop it from the awaited list"
            )
        if not isinstance(_stub_mod, ModuleStub):  # a real module already there keeps its own coroutines
            continue
        for _fn in _tree.body:
            if isinstance(_fn, ast.AsyncFunctionDef) and not _fn.name.startswith("_"):
                setattr(_stub_mod, _fn.name, AsyncMock(return_value=_AWAITED_RESULTS.get(_fn.name)))


def _install_service_stubs(lifetime, conftest_dir: Path) -> None:
    """The ``services`` package, its stubbed children, and the awaitable ``self_model_store`` bindings."""
    _install_services_package(lifetime, conftest_dir)
    _stub_service_children(lifetime, conftest_dir)
    _make_self_model_store_awaitable()
    _make_service_stubs_awaitable(conftest_dir)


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
def install_stubs_before_real_load(lifetime, conftest_dir: Path, slm_root: Path) -> None:
    """Everything conftest.py installed before it real-loads ``services.*`` modules, in the same order."""
    install_api_package(lifetime, conftest_dir)
    _stub_config_and_sqlalchemy(lifetime)
    _stub_models(lifetime)
    _install_role_columns()
    _load_real_model_schemas(slm_root)
    _install_service_stubs(lifetime, conftest_dir)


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
# probe can tell "absent" from "not yet imported". The import stays inside this function (#23141) because
# it must really import the package to detect it; a find_spec check would not see a broken install.
def _stub_python_multipart() -> None:
    """Stub ``python_multipart`` unless the real package is importable (#3525, #15531)."""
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
_UM_STUBS = (
    "database models models.api_key models.user schemas schemas.api_key schemas.mfa schemas.sso schemas.user services"
    " services.api_key_service services.base_service services.mfa_service services.sso_service"
    " services.organization_service services.team_service services.user_service"  # #11794: services/__init__ imports
)


def _stub_user_management(lifetime, slm_root: Path) -> None:
    """Real packages over their dirs, not MagicMocks (pytest reads ``pytest_plugins`` off them) (#22630)."""
    for _m in ("user_management", "user_management.services"):
        if lifetime.claim(_m):  # a foreign package under the name fails loudly (#23021)
            lifetime.install(_m, types.ModuleType(_m))
        sys.modules[_m].__path__ = [str(slm_root.joinpath(*_m.split(".")))]
    for _m in ("user_management", *(f"user_management.{_c}" for _c in _UM_STUBS.split())):
        _stub(_m, lifetime)
    # pytest returns the package above, so services/__init__ never runs: bind its __all__ from the stubbed children.
    ums = sys.modules["user_management.services"]
    ums.BaseService, ums.TenantContext = ums.base_service.BaseService, ums.base_service.TenantContext
    ums.OrganizationService, ums.TeamService = (
        ums.organization_service.OrganizationService,
        ums.team_service.TeamService,
    )
    ums.UserService = ums.user_service.UserService


def _install_vault_client_stub(lifetime) -> None:
    """The typed ``vault_client`` stub; the real one loads aiohttp + SSOT config (#22630)."""
    vc = types.ModuleType("user_management.services.vault_client")
    vc.VaultClientError = type("VaultClientError", (Exception,), {})
    lifetime.install(vc.__name__, vc)


def install_stubs_after_real_load(lifetime, slm_root: Path) -> None:
    """Everything conftest.py installed after it real-loads ``services.*`` modules, in the same order."""
    _stub_python_multipart()
    _stub_user_management(lifetime, slm_root)
    _install_vault_client_stub(lifetime)
