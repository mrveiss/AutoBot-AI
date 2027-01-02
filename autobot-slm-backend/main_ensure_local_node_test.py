# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Unit tests for _ensure_local_node() lifespan helper (#3225).

Verifies that the SLM manager self-registers on every startup and self-heals
a stale IP when SLM_EXTERNAL_URL has been corrected, without importing the
full FastAPI application stack.
"""

import ast
import contextlib
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.testkit.module_loader import load_module_stubbed
from tools.lint._parse_cache import parse

# ---------------------------------------------------------------------------
# Path bootstrap
# ---------------------------------------------------------------------------
# This file sits directly in autobot-slm-backend/, so the SLM root is
# .parent — .parent.parent resolved to the REPO root, whose (different)
# main.py has no _ensure_local_node, erroring every test at setup (#11798).
_SLM_ROOT = Path(__file__).parent
if str(_SLM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SLM_ROOT))

# ---------------------------------------------------------------------------
# models.database stand-ins for the lazy import inside _ensure_local_node().
# #11798: the old MagicMock Node/NodeRole never carried constructor kwargs as
# attributes, so none of the created-row assertions could hold; and the old
# ``sys.modules.setdefault`` never installed anything because the root
# conftest already stubs "models.database".  Kwargs-to-attributes factories
# are swapped in per-test via the autouse fixture below (patch.dict restores).
# ---------------------------------------------------------------------------


class _ColumnMeta(type):
    """Class-level attribute access (Node.node_id in select().where()) → mock column."""

    def __getattr__(cls, name):
        return MagicMock(name=f"{cls.__name__}.{name}")


class _AttrObj(metaclass=_ColumnMeta):
    """Minimal ORM-row stand-in: constructor kwargs become attributes."""

    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


_models_db_stub = MagicMock()
_models_db_stub.Node = type("Node", (_AttrObj,), {})
_models_db_stub.NodeRole = type("NodeRole", (_AttrObj,), {})
_models_db_stub.NodeStatus = SimpleNamespace(ONLINE=SimpleNamespace(value="online"))

# ---------------------------------------------------------------------------
# Constants that must match main.py
# ---------------------------------------------------------------------------
_NODE_ID = "00-SLM-Manager"
_ROLES = ["slm-backend", "slm-frontend", "slm-database", "slm-monitoring"]


# ---------------------------------------------------------------------------
# Session / DB helpers
# ---------------------------------------------------------------------------
def _make_mock_node(ip: str = "10.0.0.1") -> MagicMock:
    node = MagicMock()
    node.node_id = _NODE_ID
    node.ip_address = ip
    return node


def _make_session(existing_node=None) -> AsyncMock:
    """Return a mock async session whose SELECT returns *existing_node*."""
    session = AsyncMock()
    execute_result = MagicMock()
    execute_result.scalar_one_or_none.return_value = existing_node
    session.execute = AsyncMock(return_value=execute_result)
    session.add = MagicMock()
    session.commit = AsyncMock()
    return session


@asynccontextmanager
async def _ctx(session: AsyncMock):
    yield session


# ---------------------------------------------------------------------------
# Load _ensure_local_node in isolation from main.py
# ---------------------------------------------------------------------------
_MAIN_STUBS = {
    "fastapi": MagicMock(),
    # main.py imports grown since this list was written (#11798):
    "fastapi.responses": MagicMock(),
    "api": MagicMock(),
    "api.code_source": MagicMock(),
    "api.memory_lifecycle_proxy": MagicMock(),
    "api.node_service_mounts": MagicMock(),
    "api.node_ssh_password_internal": MagicMock(),
    "api.code_sync": MagicMock(),
    "api.performance": MagicMock(),
    "api.personality_proxy": MagicMock(),
    "api.voice_proxy": MagicMock(),
    "autobot_shared.integrity_manifest": MagicMock(),
    "config": MagicMock(),
    "middleware": MagicMock(),
    "services.a2a_card_fetcher": MagicMock(),
    "services.auth": MagicMock(),
    "services.compose_fleet": MagicMock(),
    "services.database": MagicMock(),
    "services.git_tracker": MagicMock(),
    "services.node_seeder": MagicMock(),
    "services.reconciler": MagicMock(),
    "services.schedule_executor": MagicMock(),
    "services.security_posture_auditor": MagicMock(),
}


def _source_of(name: str) -> Path | None:
    """The first-party file *name* loads from (a directory for a namespace package), or None if there is none."""
    root = _SLM_ROOT.parent if name.split(".")[0] == "autobot_shared" else _SLM_ROOT
    path = root.joinpath(*name.split("."))
    candidates = (path.with_suffix(".py"), path / "__init__.py", path)
    return next((found for found in candidates if found.exists()), None)


def _is_first_party(name: str) -> bool:
    top = name.split(".")[0]
    return top == "autobot_shared" or (_SLM_ROOT / f"{top}.py").is_file() or (_SLM_ROOT / top / "__init__.py").is_file()


def _runs_at_load(node: ast.AST) -> bool:
    """False for a function body and for a ``TYPE_CHECKING`` or ``__main__`` block."""
    if isinstance(node, ast.If):
        test = ast.dump(node.test)
        return "TYPE_CHECKING" not in test and "__main__" not in test
    return not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))


def _imports_at_load(node: ast.AST, package: tuple[str, ...] = ()) -> set[str]:
    """Modules imported when *node*'s file is executed; *package* resolves its relative imports."""
    found: set[str] = set()
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.Import):
            found.update(alias.name for alias in child.names)
        elif isinstance(child, ast.ImportFrom):
            base = list(package[: len(package) - child.level + 1]) if child.level else []
            module = ".".join(base + ([child.module] if child.module else []))
            found.add(module)
            found.update(f"{module}.{a.name}" for a in child.names if _source_of(f"{module}.{a.name}"))
        elif _runs_at_load(child):
            found |= _imports_at_load(child, package)
    return found


def _unstubbed(imports: set[str], stubs: dict) -> list[str]:
    """Imports below a stubbed package that have no stub of their own.

    A ``MagicMock`` has no ``__path__``, so Python cannot import anything below it: these are the imports that
    cannot load without a stub. Every other import resolves as usual and needs none.
    """
    return sorted(
        name
        for name in imports
        if name not in stubs
        and any(isinstance(stubs.get(name.rsplit(".", depth)[0]), MagicMock) for depth in range(1, name.count(".") + 1))
    )


def _imports_of(module: str, source: Path) -> set[str]:
    parts = tuple(module.split("."))
    package = parts if source.name == "__init__.py" else parts[:-1]
    return _imports_at_load(parse(source.read_text(encoding="utf-8")), package)


def _main_load_imports() -> dict[str, str]:
    """``{import: first module seen to make it}`` for main.py and every unstubbed first-party module under it.

    It also follows modules the SLM conftest replaces, so it can ask for more than one run loads, not for less.
    """
    importers: dict[str, str] = {}
    queue, walked = [("main", _SLM_ROOT / "main.py")], set()
    while queue:
        module, source = queue.pop()
        for name in sorted(_imports_of(module, source)):
            importers.setdefault(name, module)
            parts = name.split(".")
            for each in (".".join(parts[:end]) for end in range(1, len(parts) + 1)):
                if each in walked or each in _MAIN_STUBS or _unstubbed({each}, _MAIN_STUBS):
                    continue
                walked.add(each)
                path = _source_of(each) if _is_first_party(each) else None
                if path is not None and path.is_file():
                    queue.append((each, path))
    return importers


def test_the_stub_list_covers_the_imports_of_main():
    """#19013: a new import under a stubbed package is named here, however deep, not as ``'api' is not a package``."""
    importers = _main_load_imports()
    assert "models.pending_backend_copy_delete" in importers, "the reader no longer follows main.py's imports"
    first_party = {name for name in importers if _is_first_party(name)}
    missing = {name: importers[name] for name in _unstubbed(first_party, _MAIN_STUBS)}
    assert not missing, f"{{import: importer}} {missing}: add each to _MAIN_STUBS in {Path(__file__).name}"
    gone = {n: importers[n] for n in first_party - set(_MAIN_STUBS) - set(missing) if _source_of(n) is None}
    assert not gone, f"{{import: importer}} {gone}: no such first-party module"


def test_the_stub_list_holds_nothing_main_does_not_need():
    """#19013: every stub is imported by main.py or by a module that loading main.py runs."""
    stale = set(_MAIN_STUBS) - set(_main_load_imports())
    assert not stale, f"stale stubs: {sorted(stale)}"


def test_only_an_import_under_a_stubbed_package_needs_a_stub():
    source = "import api.new_one\nfrom services.fresh import x\ndef f():\n    import api.lazy\n"
    assert _unstubbed(_imports_at_load(parse(source)), {"api": MagicMock()}) == ["api.new_one"]


@pytest.fixture(autouse=True)
def _models_db_active():
    """Swap the attribute-bearing models.database stand-in in per test."""
    with patch.dict(sys.modules, {"models": MagicMock(), "models.database": _models_db_stub}):
        yield


def _patched_seams(mod, mock_db):
    """ExitStack patching the module seams every test needs (#11798).

    - ``settings.slm_node_id``: env-driven since #9956 — pin the sentinel.
    - ``_compose_nodes_enabled``: the stubbed compose_fleet returns a truthy
      MagicMock, which would route every test into the compose static-IP branch.
    - ``heal_existing_slm_node_roles``: the stub module attribute is not awaitable (#19197 moved
      the existing-node role heal, including ``sync_slm_node_roles``, into services.node_seeder).
    """
    stack = contextlib.ExitStack()
    stack.enter_context(patch.object(mod, "db_service", mock_db))
    _settings = MagicMock()
    _settings.slm_node_id = _NODE_ID
    stack.enter_context(patch.object(mod, "settings", _settings))
    stack.enter_context(patch.object(mod, "_compose_nodes_enabled", MagicMock(return_value=False)))
    stack.enter_context(patch.object(mod, "heal_existing_slm_node_roles", AsyncMock()))
    return stack


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
class TestEnsureLocalNode:
    """Tests for _ensure_local_node() (#3225)."""

    def setup_method(self):
        self._mod = load_module_stubbed("isolated_main", _SLM_ROOT / "main.py", _MAIN_STUBS)
        self._fn = self._mod._ensure_local_node

    # ------------------------------------------------------------------
    # Node absent — creates Node + 4 NodeRole records
    # ------------------------------------------------------------------
    @pytest.mark.asyncio
    async def test_creates_node_when_absent(self):
        """A new Node and four NodeRole rows are inserted when none exist."""
        session = _make_session(existing_node=None)
        added_objects: list = []
        session.add = MagicMock(side_effect=added_objects.append)

        mock_db = MagicMock()
        mock_db.session = MagicMock(return_value=_ctx(session))

        with _patched_seams(self._mod, mock_db), patch.dict(os.environ, {"SLM_EXTERNAL_URL": "https://192.168.1.50"}):
            await self._fn()

        # 1 Node + 4 NodeRole = 5 objects
        assert len(added_objects) == 5

        node_obj = added_objects[0]
        assert node_obj.node_id == _NODE_ID
        assert node_obj.ip_address == "192.168.1.50"
        assert node_obj.status == "online"
        assert node_obj.roles == _ROLES

        role_names = {obj.role_name for obj in added_objects[1:]}
        assert role_names == set(_ROLES)

        session.commit.assert_awaited_once()

    # ------------------------------------------------------------------
    # Node present, IP current — idempotent, no writes
    # ------------------------------------------------------------------
    @pytest.mark.asyncio
    async def test_idempotent_when_ip_unchanged(self):
        """No DB write occurs when the node already has the correct IP."""
        current_ip = "192.168.1.50"
        existing = _make_mock_node(ip=current_ip)
        session = _make_session(existing_node=existing)

        mock_db = MagicMock()
        mock_db.session = MagicMock(return_value=_ctx(session))

        with _patched_seams(self._mod, mock_db), patch.dict(os.environ, {"SLM_EXTERNAL_URL": f"https://{current_ip}"}):
            await self._fn()

        session.add.assert_not_called()
        # #11798: the existing-node path now also heals detected_roles and
        # syncs role rows, committing unconditionally — "idempotent" means no
        # NEW rows, not no commit.
        session.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_existing_node_goes_through_the_role_heal(self):
        """#19197: an existing SLM node's roles are healed (declared + synced) via node_seeder."""
        current_ip = "192.168.1.50"
        existing = _make_mock_node(ip=current_ip)
        session = _make_session(existing_node=existing)
        mock_db = MagicMock()
        mock_db.session = MagicMock(return_value=_ctx(session))
        heal = AsyncMock()

        with (
            _patched_seams(self._mod, mock_db),
            patch.object(self._mod, "heal_existing_slm_node_roles", heal),
            patch.dict(os.environ, {"SLM_EXTERNAL_URL": f"https://{current_ip}"}),
        ):
            await self._fn()

        heal.assert_awaited_once()
        args = heal.await_args.args
        assert args[0] is session and args[1] is existing and args[2] == _NODE_ID
        assert "slm-database" in args[3], "the SLM's own roles are what gets declared"

    @pytest.mark.asyncio
    async def test_existing_node_missing_a_role_gets_it_declared_and_keeps_the_others(self):
        """#19201: self-registration with the real heal declares ``slm-database`` and removes no role."""
        seeder = load_module_stubbed(
            "isolated_node_seeder",
            _SLM_ROOT / "services" / "node_seeder.py",
            {"models.database": MagicMock(), "sqlalchemy.ext.asyncio": MagicMock()},
        )
        current_ip = "192.168.1.50"
        existing = _make_mock_node(ip=current_ip)
        existing.roles, existing.detected_roles = ["slm-backend", "custom"], []
        session = _make_session(existing_node=existing)
        mock_db = MagicMock()
        mock_db.session = MagicMock(return_value=_ctx(session))

        with (
            _patched_seams(self._mod, mock_db),
            patch.object(self._mod, "heal_existing_slm_node_roles", seeder.heal_existing_slm_node_roles),
            patch.object(seeder, "sync_slm_node_roles", AsyncMock()),
            patch.dict(os.environ, {"SLM_EXTERNAL_URL": f"https://{current_ip}"}),
        ):
            await self._fn()

        assert existing.roles == ["slm-backend", "custom", "slm-frontend", "slm-database", "slm-monitoring"]

    # ------------------------------------------------------------------
    # Node present, IP stale — updates IP field only
    # ------------------------------------------------------------------
    @pytest.mark.asyncio
    async def test_heals_stale_ip(self):
        """Stale ip_address on existing node is updated to match SLM_EXTERNAL_URL."""
        old_ip = "10.0.0.1"
        new_ip = "192.168.1.99"
        existing = _make_mock_node(ip=old_ip)
        session = _make_session(existing_node=existing)

        mock_db = MagicMock()
        mock_db.session = MagicMock(return_value=_ctx(session))

        with _patched_seams(self._mod, mock_db), patch.dict(os.environ, {"SLM_EXTERNAL_URL": f"https://{new_ip}"}):
            await self._fn()

        assert existing.ip_address == new_ip
        session.commit.assert_awaited_once()
        session.add.assert_not_called()

    # ------------------------------------------------------------------
    # No SLM_EXTERNAL_URL — falls back to UDP probe or 127.0.0.1
    # ------------------------------------------------------------------
    @pytest.mark.asyncio
    async def test_fallback_ip_when_no_env(self):
        """When SLM_EXTERNAL_URL is absent a non-empty IP is still determined."""
        session = _make_session(existing_node=None)
        added_objects: list = []
        session.add = MagicMock(side_effect=added_objects.append)

        mock_db = MagicMock()
        mock_db.session = MagicMock(return_value=_ctx(session))

        env_without_url = {k: v for k, v in os.environ.items() if k != "SLM_EXTERNAL_URL"}

        with _patched_seams(self._mod, mock_db), patch.dict(os.environ, env_without_url, clear=True):
            await self._fn()

        node_obj = added_objects[0]
        assert node_obj.ip_address  # not empty / None

    # ------------------------------------------------------------------
    # Correct node_id sentinel
    # ------------------------------------------------------------------
    @pytest.mark.asyncio
    async def test_node_id_is_slm_manager_sentinel(self):
        """Created node always uses the '00-SLM-Manager' sentinel ID."""
        session = _make_session(existing_node=None)
        added_objects: list = []
        session.add = MagicMock(side_effect=added_objects.append)

        mock_db = MagicMock()
        mock_db.session = MagicMock(return_value=_ctx(session))

        with _patched_seams(self._mod, mock_db), patch.dict(os.environ, {"SLM_EXTERNAL_URL": "https://10.10.10.1"}):
            await self._fn()

        node_obj = added_objects[0]
        assert node_obj.node_id == "00-SLM-Manager"
        assert node_obj.ansible_name == "00-SLM-Manager"

    # ------------------------------------------------------------------
    # NodeRole metadata
    # ------------------------------------------------------------------
    @pytest.mark.asyncio
    async def test_node_roles_have_correct_metadata(self):
        """Created NodeRole rows carry assignment_type='auto' and status='active'."""
        session = _make_session(existing_node=None)
        added_objects: list = []
        session.add = MagicMock(side_effect=added_objects.append)

        mock_db = MagicMock()
        mock_db.session = MagicMock(return_value=_ctx(session))

        with _patched_seams(self._mod, mock_db), patch.dict(os.environ, {"SLM_EXTERNAL_URL": "https://10.10.10.1"}):
            await self._fn()

        role_objs = added_objects[1:]
        assert len(role_objs) == 4
        for role_obj in role_objs:
            assert role_obj.assignment_type == "auto"
            assert role_obj.status == "active"
            assert role_obj.node_id == _NODE_ID

    # ------------------------------------------------------------------
    # HTTPS URL with port is parsed correctly
    # ------------------------------------------------------------------
    @pytest.mark.asyncio
    async def test_parses_url_with_port(self):
        """IP is extracted correctly from URLs that include a port number."""
        session = _make_session(existing_node=None)
        added_objects: list = []
        session.add = MagicMock(side_effect=added_objects.append)

        mock_db = MagicMock()
        mock_db.session = MagicMock(return_value=_ctx(session))

        # URL includes port — regex must not capture the port as part of IP
        with (
            _patched_seams(self._mod, mock_db),
            patch.dict(os.environ, {"SLM_EXTERNAL_URL": "https://172.16.0.10:8443"}),
        ):
            await self._fn()

        node_obj = added_objects[0]
        assert node_obj.ip_address == "172.16.0.10"


class TestEnsureAdminUser:
    """What startup does with the admin name it looked up (#22504)."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("found", "created", "synced"),
        [((None, True), 0, 0), ((None, False), 1, 0), ((SimpleNamespace(username="admin"), False), 0, 1)],
        ids=["ambiguous-pair", "absent", "present"],
    )
    async def test_an_ambiguous_admin_name_neither_creates_nor_changes_an_account(self, found, created, synced):
        mod = load_module_stubbed("isolated_main_admin", _SLM_ROOT / "main.py", _MAIN_STUBS)
        seams = {
            "services.admin_seed_password": MagicMock(),
            "user_management.database": SimpleNamespace(get_slm_session=lambda: _ctx(_make_session())),
            "user_management.services.admin_bootstrap": SimpleNamespace(
                find_startup_admin=AsyncMock(return_value=found)
            ),
        }
        with (
            patch.dict(sys.modules, seams),
            patch.object(mod, "_create_admin", AsyncMock()) as create,
            patch.object(mod, "_sync_existing_admin", AsyncMock()) as sync,
        ):
            await mod._ensure_admin_user()
        assert (create.await_count, sync.await_count) == (created, synced)
