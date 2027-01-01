# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Endpoint coverage for the rewritten SLM nodes-CRUD and stateful routers (#12515).

Follow-up to #12455, which deleted three dead ``autobot-backend`` tests
(``nodes_api_test.py``, ``stateful_api_test.py``, ``websockets_test.py``)
because they imported symbols removed in the layer-separation refactor
(``get_db_service``, ``StatefulServiceManager``, ``SLMWebSocketManager``, …).
The rewritten ``autobot-slm-backend`` routers use ``Depends(get_db)``
(``AsyncSession``) + ``get_current_user`` and had only narrow regression
coverage.  This module exercises the CURRENT code paths.

Strategy (mirrors ``tests/api/test_nodes_list_timeout.py``): the root
conftest stubs ``sqlalchemy``/``models.database``/``models.schemas`` as
MagicMocks for import-time safety, so we snapshot the REAL modules once,
swap them in to import ``api.nodes``/``api.stateful`` with real FastAPI/
pydantic/ORM machinery, and drive the endpoints against a genuine
in-memory SQLite ``AsyncSession`` (aiosqlite).  This tests real query
logic, real 404s, and real ``model_validate`` contracts — not mock
identity.  The route functions are called directly (no TestClient), so
``get_current_user`` is satisfied by passing ``_={"admin": True}`` for the
already-authenticated principal.

Gaps (documented, not force-tested):
- ``verify_replication_sync`` happy path and ``verify_data`` redis path
  reach ``replication_service``/SSH subprocess infra that cannot be unit-tested
  without a live Redis + SSH target; only their 404 / non-redis branches are covered.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from _real_orm_import import build_real_modules, real_modules_swapped
from fastapi import HTTPException

_SLM_ROOT = Path(__file__).resolve().parents[2]
if str(_SLM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SLM_ROOT))

_REAL_MODULES = build_real_modules(("models.database", "models.schemas", "services.code_status"))


def _load_api_module(dotted: str):
    """Import a real ``api.*`` router module under the real-module swap."""
    with real_modules_swapped(_REAL_MODULES):
        sys.modules.pop(dotted, None)
        sys.modules.pop("services.node_events", None)  # re-bind to the real models (#17856)
        sys.modules.pop("services.restore_record", None)  # the same (#24387)
        return importlib.import_module(dotted)


# Import the routers + real ORM/schemas once under the swap; the bound
# references (real Node/select/etc.) survive after stubs are restored.
_nodes = _load_api_module("api.nodes")
_stateful = _load_api_module("api.stateful")
_db_models = _REAL_MODULES["models.database"]
_schemas = _REAL_MODULES["models.schemas"]

Base = _db_models.Base
Node = _db_models.Node
NodeStatus = _db_models.NodeStatus
Backup = _db_models.Backup
BackupStatus = _db_models.BackupStatus
Replication = _db_models.Replication
ReplicationStatus = _db_models.ReplicationStatus

NodeCreate = _schemas.NodeCreate
NodeUpdate = _schemas.NodeUpdate
BackupCreate = _schemas.BackupCreate
ReplicationCreate = _schemas.ReplicationCreate
DataVerifyRequest = _schemas.DataVerifyRequest

with real_modules_swapped(_REAL_MODULES):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# Any already-authenticated principal — the route functions only receive the
# decoded payload (the auth dependency itself is not exercised here).
_PRINCIPAL = {"admin": True, "role": "admin", "sub": "tester"}


def _use_service_double(monkeypatch, **methods) -> None:
    """Bind ``_stateful.replication_service`` to a plain double carrying *methods*.

    The global is the conftest's MagicMock stub. pytest >= 9.2 ``monkeypatch.setattr``
    reads the original statically, misses a mock's auto-child, and its undo
    ``delattr``s it, so the next test's patch raises ``AttributeError`` (#19878).
    """
    monkeypatch.setattr(_stateful, "replication_service", types.SimpleNamespace(**methods))


async def _close_session_and_engine(session, engine) -> None:
    """Close *session*, then dispose *engine*, without using ``__aexit__``.

    ``AsyncSession.__aexit__`` closes through
    ``await asyncio.shield(asyncio.create_task(self.close()))``.  Any test in
    this package that has replaced ``asyncio.create_task`` and whose
    ``monkeypatch`` undo is ordered *after* this teardown therefore hands
    ``shield`` a non-awaitable: the close is abandoned mid-flight and the
    aiosqlite connection stays checked out until the garbage collector
    terminates it (the ``SAWarning`` behind the xdist controller crash).
    Registering any fixture finalizer in this package is enough to produce that
    ordering, which made the old spelling a tripwire rather than a bug (#13329).

    ``AsyncSession.close()`` is a plain coroutine, so awaiting it directly is
    equivalent and depends on nothing global.  ``engine.dispose()`` runs from a
    ``finally`` so a failed close can never leave a half-open transport behind.
    """
    try:
        await session.close()
    finally:
        await engine.dispose()


@pytest.fixture
async def db():
    """A fresh real in-memory SQLite AsyncSession per test."""
    with real_modules_swapped(_REAL_MODULES):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    session = async_sessionmaker(engine, expire_on_commit=False)()  # canonical: ignore py-adhoc-db-engine
    try:
        yield session
    finally:
        await _close_session_and_engine(session, engine)


# ---------------------------------------------------------------------------
# #13329 — the finalizer-ordering pin
# ---------------------------------------------------------------------------

_REAL_CREATE_TASK = asyncio.create_task
_REAL_FIRE_AND_FORGET = _stateful.fire_and_forget


@pytest.fixture(autouse=True)
def finalizer_ordering_guard(request, monkeypatch):
    """Hold this module to the fixture ordering that used to break its teardown.

    ``db`` previously closed its session through
    ``AsyncSession.__aexit__`` → ``await asyncio.shield(asyncio.create_task(...))``
    while ``no_bg_tasks`` had ``asyncio.create_task`` replaced on the *shared*
    ``asyncio`` module.  Requesting ``monkeypatch`` as a parameter here — plus
    the ``addfinalizer`` below — puts ``monkeypatch``'s undo *underneath* ``db``
    on the finalizer stack, so the undo runs after ``db`` tears down.  That
    ordering is what turned the fixture into a tripwire: any fixture finalizer
    anywhere in ``tests/api`` produced it, and it cost 9 teardown errors plus a
    leaked aiosqlite connection (#13329).

    Autouse and unconditional on purpose: every test in this module now runs
    under the ordering, so a regression cannot hide behind a single test case.
    """
    request.addfinalizer(lambda: None)


async def test_db_teardown_survives_a_replaced_global_create_task(db, monkeypatch):
    """``db`` must tear down even with a non-awaitable ``asyncio.create_task``.

    ``monkeypatch``'s undo is ordered after ``db``'s teardown (see
    ``finalizer_ordering_guard``), so the replacement below is still live while
    the session closes — the exact interpreter state that raised
    ``TypeError: An asyncio.Future, a coroutine or an awaitable is required``.
    """
    monkeypatch.setattr(asyncio, "create_task", lambda *a, **kw: MagicMock())
    assert db.is_active


def test_no_bg_tasks_leaves_the_shared_asyncio_module_untouched(no_bg_tasks):
    """The patch stays inside ``api.stateful``; shared ``asyncio`` is untouched.

    #15524 moved it from an ``asyncio`` shim to the module's own
    ``fire_and_forget``. The #13329 invariant is unchanged: SQLAlchemy's async
    teardown shares the process-wide ``asyncio``, so it must be exactly as found.
    """
    assert asyncio.create_task is _REAL_CREATE_TASK
    assert _stateful.asyncio is asyncio
    assert _stateful.fire_and_forget is not _REAL_FIRE_AND_FORGET


async def _insert_node(db, node_id: str, ip: str = "10.0.0.10", **overrides) -> Node:
    """Persist a minimal online Node row and return it."""
    node = Node(
        node_id=node_id,
        hostname=overrides.get("hostname", f"host-{node_id}"),
        ip_address=ip,
        status=overrides.get("status", NodeStatus.ONLINE.value),
    )
    db.add(node)
    await db.commit()
    await db.refresh(node)
    return node


# ---------------------------------------------------------------------------
# Nodes CRUD (api/nodes.py) — list / create / get / update / delete
# ---------------------------------------------------------------------------


class TestNodesCrud:
    """The rewritten get_db/auth-based nodes router (#12515)."""

    async def test_list_empty(self, db):
        result = await _nodes.list_nodes(db=db, _=_PRINCIPAL, status_filter=None, page=1, per_page=20)
        assert result.total == 0
        assert result.nodes == []
        assert result.page == 1

    async def test_create_returns_201_shape_and_persists(self, db):
        node_data = NodeCreate(
            hostname="web-1",
            ansible_name="web-1",
            ip_address="10.0.0.21",
            import_existing=True,  # -> ONLINE, and skips enrollment path
            auth_method="key",  # avoid the password-encryption (mocked) branch
        )
        created = await _nodes.create_node(node_data=node_data, db=db, _=_PRINCIPAL)

        assert created.hostname == "web-1"
        assert created.ip_address == "10.0.0.21"
        assert created.status == NodeStatus.ONLINE.value

        # Persisted and visible through the list endpoint.
        listed = await _nodes.list_nodes(db=db, _=_PRINCIPAL, status_filter=None, page=1, per_page=20)
        assert listed.total == 1
        assert listed.nodes[0].node_id == created.node_id

    async def test_create_pending_when_not_imported(self, db):
        node_data = NodeCreate(hostname="p-1", ansible_name="p-1", ip_address="10.0.0.22", auth_method="key")
        created = await _nodes.create_node(node_data=node_data, db=db, _=_PRINCIPAL)
        assert created.status == NodeStatus.PENDING.value

    async def test_create_duplicate_ip_rejected_400(self, db):
        await _insert_node(db, "n-dup", ip="10.0.0.30")
        node_data = NodeCreate(hostname="dup", ansible_name="dup", ip_address="10.0.0.30", auth_method="key")
        with pytest.raises(HTTPException) as exc:
            await _nodes.create_node(node_data=node_data, db=db, _=_PRINCIPAL)
        assert exc.value.status_code == 400

    async def test_get_returns_node(self, db):
        await _insert_node(db, "n-get", ip="10.0.0.40")
        got = await _nodes.get_node(node_id="n-get", db=db, _=_PRINCIPAL)
        assert got.node_id == "n-get"
        assert got.ip_address == "10.0.0.40"

    async def test_get_not_found_404(self, db):
        with pytest.raises(HTTPException) as exc:
            await _nodes.get_node(node_id="ghost", db=db, _=_PRINCIPAL)
        assert exc.value.status_code == 404

    async def test_update_mutates_fields(self, db):
        await _insert_node(db, "n-upd", ip="10.0.0.50")
        updated = await _nodes.update_node(
            node_id="n-upd",
            node_data=NodeUpdate(hostname="renamed"),
            db=db,
            _=_PRINCIPAL,
        )
        assert updated.hostname == "renamed"
        # Round-trips through a fresh read.
        reread = await _nodes.get_node(node_id="n-upd", db=db, _=_PRINCIPAL)
        assert reread.hostname == "renamed"

    async def test_update_not_found_404(self, db):
        with pytest.raises(HTTPException) as exc:
            await _nodes.update_node(node_id="ghost", node_data=NodeUpdate(hostname="x"), db=db, _=_PRINCIPAL)
        assert exc.value.status_code == 404

    async def test_delete_removes_node(self, db):
        await _insert_node(db, "n-del", ip="10.0.0.60")
        result = await _nodes.delete_node(node_id="n-del", db=db, _=_PRINCIPAL)
        assert result is None  # 204 No Content
        with pytest.raises(HTTPException) as exc:
            await _nodes.get_node(node_id="n-del", db=db, _=_PRINCIPAL)
        assert exc.value.status_code == 404

    async def test_delete_not_found_404(self, db):
        with pytest.raises(HTTPException) as exc:
            await _nodes.delete_node(node_id="ghost", db=db, _=_PRINCIPAL)
        assert exc.value.status_code == 404

    async def test_list_status_filter_narrows(self, db):
        await _insert_node(db, "n-online", ip="10.0.0.71", status=NodeStatus.ONLINE.value)
        await _insert_node(db, "n-offline", ip="10.0.0.72", status=NodeStatus.OFFLINE.value)
        online = await _nodes.list_nodes(
            db=db, _=_PRINCIPAL, status_filter=NodeStatus.ONLINE.value, page=1, per_page=20
        )
        assert online.total == 1
        assert online.nodes[0].node_id == "n-online"


# ---------------------------------------------------------------------------
# Stateful REST (api/stateful.py) — backups + replications
# ---------------------------------------------------------------------------


@pytest.fixture
def no_bg_tasks(monkeypatch):
    """Neutralise the fire-and-forget background jobs.

    ``create_backup``/``start_replication``/``restore_backup`` kick off async
    jobs that reach real backup/replication services (stubbed MagicMocks here).
    Scheduling those would either raise (MagicMock isn't a coroutine) or leak
    'never retrieved' task warnings, so scheduling is replaced with a no-op that
    closes the coroutine for the duration of the test.

    #13329: the replacement goes on the *router module's* binding, never on a
    shared module. Patching ``asyncio.create_task`` on the real ``asyncio``
    object mutated the one copy the whole process shares — including the one
    SQLAlchemy's ``AsyncSession.__aexit__`` calls — so every unrelated async
    teardown in this package got a ``MagicMock`` back until the undo ran.
    #15524: the jobs now route through ``fire_and_forget``, so the old
    ``asyncio`` shim stubbed a call nobody makes; patching the module's own
    ``fire_and_forget`` keeps that blast radius, as #13329 requires.
    """

    def _never_run(coro, **_):
        coro.close()
        return asyncio.Future()  # stands for a task that has not ended; its holds stay

    monkeypatch.setattr(_stateful, "fire_and_forget", _never_run)
    monkeypatch.setattr(sys.modules["services.backup_jobs"], "_held", set())  # and end with the test


@pytest.fixture
def add_completed_backup(db, monkeypatch, tmp_path):
    """Store a completed Redis backup; its file is in backup storage unless another *path* is given."""
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setitem(sys.modules, "services.backup", types.SimpleNamespace(BACKUP_STORAGE_DIR=storage))

    async def _add(backup_id: str, node_id: str = "n-any", path: str | None = None) -> Backup:
        if path is None:
            path = str(storage / f"{backup_id}.rdb")
            await asyncio.to_thread(Path(path).write_bytes, b"REDIS")
        row = Backup(
            backup_id=backup_id,
            node_id=node_id,
            service_type="redis",
            status=BackupStatus.COMPLETED.value,
            backup_path=path,
        )
        db.add(row)
        await db.commit()
        return row

    _add.storage = storage
    return _add


class TestStatefulBackups:
    """Backup endpoints on the SQLAlchemy-backed stateful router (#12515)."""

    async def test_list_backups_empty(self, db):
        result = await _stateful.list_backups(
            db=db, _=_PRINCIPAL, node_id=None, service_type=None, status_filter=None, page=1, per_page=20
        )
        assert result.total == 0
        assert result.backups == []

    async def test_create_backup_201_for_existing_node(self, db, no_bg_tasks):
        await _insert_node(db, "n-bk", ip="10.0.0.80")
        created = await _stateful.create_backup(
            request=BackupCreate(node_id="n-bk", service_type="redis"),
            db=db,
            _=_PRINCIPAL,
        )
        assert created.node_id == "n-bk"
        assert created.status == BackupStatus.PENDING.value
        assert created.backup_id
        # #24267: held for its job, so the delete route refuses it until that job ends.
        assert sys.modules["services.backup_jobs"].may_still_start(created.backup_id)

        listed = await _stateful.list_backups(
            db=db, _=_PRINCIPAL, node_id=None, service_type=None, status_filter=None, page=1, per_page=20
        )
        assert listed.total == 1

    async def test_create_backup_unknown_node_404(self, db, no_bg_tasks):
        with pytest.raises(HTTPException) as exc:
            await _stateful.create_backup(
                request=BackupCreate(node_id="ghost", service_type="redis"), db=db, _=_PRINCIPAL
            )
        assert exc.value.status_code == 404

    async def test_get_backup_roundtrip_and_404(self, db, no_bg_tasks):
        await _insert_node(db, "n-bk2", ip="10.0.0.81")
        created = await _stateful.create_backup(
            request=BackupCreate(node_id="n-bk2", service_type="redis"), db=db, _=_PRINCIPAL
        )
        got = await _stateful.get_backup(backup_id=created.backup_id, db=db, _=_PRINCIPAL)
        assert got.backup_id == created.backup_id

        with pytest.raises(HTTPException) as exc:
            await _stateful.get_backup(backup_id="nope", db=db, _=_PRINCIPAL)
        assert exc.value.status_code == 404

    async def test_restore_rejects_non_completed_backup_400(self, db, no_bg_tasks):
        await _insert_node(db, "n-bk3", ip="10.0.0.82")
        created = await _stateful.create_backup(
            request=BackupCreate(node_id="n-bk3", service_type="redis"), db=db, _=_PRINCIPAL
        )
        # Fresh backup is PENDING, not COMPLETED -> cannot restore.
        with pytest.raises(HTTPException) as exc:
            await _stateful.restore_backup(backup_id=created.backup_id, db=db, _=_PRINCIPAL)
        assert exc.value.status_code == 400

    async def test_restore_completed_backup_starts_job(self, db, no_bg_tasks, add_completed_backup):
        await add_completed_backup("bk-done")
        result = await _stateful.restore_backup(backup_id="bk-done", db=db, _=_PRINCIPAL)
        assert result.success is True
        assert result.job_id

    async def test_a_second_restore_to_the_same_node_409(self, db, no_bg_tasks, add_completed_backup):
        """#24367: two restores at once would swap each other's data files."""
        for backup_id in ("bk-first", "bk-second"):
            await add_completed_backup(backup_id, node_id="n-one-at-a-time")
        first = await _stateful.restore_backup(backup_id="bk-first", db=db, _=_PRINCIPAL)
        with pytest.raises(HTTPException) as exc:
            await _stateful.restore_backup(backup_id="bk-second", db=db, _=_PRINCIPAL)
        assert first.success is True
        assert exc.value.status_code == 409 and "already running" in exc.value.detail

    @pytest.mark.parametrize("where", ["on the node", "gone from storage", "no path"])
    async def test_an_old_backup_without_a_file_on_the_server_says_so(
        self, db, no_bg_tasks, add_completed_backup, where
    ):
        """#24375: shown in the list and on its own, refused at restore, and the stored entry stays as it is."""
        gone = str(add_completed_backup.storage / "gone.rdb")
        path = {"on the node": "/var/lib/redis/dump.rdb", "gone from storage": gone, "no path": ""}[where]
        row = await add_completed_backup("bk-old", node_id="n-old", path=path)
        await add_completed_backup("bk-good", node_id="n-old")

        listed = await _stateful.list_backups(
            db=db, _=_PRINCIPAL, node_id="n-old", service_type=None, status_filter=None, page=1, per_page=20
        )
        got = await _stateful.get_backup(backup_id="bk-old", db=db, _=_PRINCIPAL)
        with pytest.raises(HTTPException) as exc:
            await _stateful.restore_backup(backup_id="bk-old", db=db, _=_PRINCIPAL)

        reason = "The file of this backup is not on the server"
        shown = {answer.backup_id: (answer.error, answer.restorable) for answer in listed.backups}
        assert shown == {"bk-old": (reason, False), "bk-good": (None, True)}
        assert (got.error, got.restorable) == (reason, False)
        assert exc.value.status_code == 409 and exc.value.detail == reason
        assert not sys.modules["services.backup_jobs"].restore_running("bk-old")
        await db.refresh(row)
        assert (row.status, row.error, row.backup_path) == (BackupStatus.COMPLETED.value, None, path)

    async def test_an_old_backup_in_an_earlier_storage_directory_is_offered(
        self, db, no_bg_tasks, add_completed_backup, tmp_path
    ):
        """#13307 moved the storage directory; the file is still on the server."""
        earlier = tmp_path / "bk-moved_20260101_000000.rdb"
        await asyncio.to_thread(earlier.write_bytes, b"REDIS")
        await add_completed_backup("bk-moved", path=str(earlier))
        got = await _stateful.get_backup(backup_id="bk-moved", db=db, _=_PRINCIPAL)
        assert (got.error, got.restorable) == (None, True)
        assert (await _stateful.restore_backup(backup_id="bk-moved", db=db, _=_PRINCIPAL)).success

    async def test_restore_missing_backup_404(self, db, no_bg_tasks):
        with pytest.raises(HTTPException) as exc:
            await _stateful.restore_backup(backup_id="ghost", db=db, _=_PRINCIPAL)
        assert exc.value.status_code == 404


class TestStatefulReplications:
    """Replication endpoints on the stateful router (#12515)."""

    async def test_list_replications_empty(self, db):
        result = await _stateful.list_replications(
            db=db, _=_PRINCIPAL, source_node_id=None, target_node_id=None, status_filter=None, page=1, per_page=20
        )
        assert result.total == 0
        assert result.replications == []

    async def test_start_replication_201(self, db, no_bg_tasks):
        await _insert_node(db, "src", ip="10.0.0.90")
        await _insert_node(db, "dst", ip="10.0.0.91")
        created = await _stateful.start_replication(
            request=ReplicationCreate(source_node_id="src", target_node_id="dst", service_type="redis"),
            db=db,
            _=_PRINCIPAL,
        )
        assert created.source_node_id == "src"
        assert created.target_node_id == "dst"
        assert created.status == ReplicationStatus.PENDING.value

        listed = await _stateful.list_replications(
            db=db, _=_PRINCIPAL, source_node_id=None, target_node_id=None, status_filter=None, page=1, per_page=20
        )
        assert listed.total == 1

    async def test_start_replication_missing_source_404(self, db, no_bg_tasks):
        await _insert_node(db, "dst2", ip="10.0.0.92")
        with pytest.raises(HTTPException) as exc:
            await _stateful.start_replication(
                request=ReplicationCreate(source_node_id="ghost", target_node_id="dst2"),
                db=db,
                _=_PRINCIPAL,
            )
        assert exc.value.status_code == 404

    async def test_start_replication_conflict_when_active_exists(self, db, no_bg_tasks):
        await _insert_node(db, "s3", ip="10.0.0.93")
        await _insert_node(db, "t3", ip="10.0.0.94")
        db.add(
            Replication(
                replication_id="rep-active",
                source_node_id="s3",
                target_node_id="t3",
                service_type="redis",
                status=ReplicationStatus.ACTIVE.value,
            )
        )
        await db.commit()
        with pytest.raises(HTTPException) as exc:
            await _stateful.start_replication(
                request=ReplicationCreate(source_node_id="s3", target_node_id="t3"),
                db=db,
                _=_PRINCIPAL,
            )
        assert exc.value.status_code == 400

    async def test_get_replication_roundtrip_and_404(self, db):
        db.add(
            Replication(
                replication_id="rep-1",
                source_node_id="a",
                target_node_id="b",
                service_type="redis",
                status=ReplicationStatus.PENDING.value,
            )
        )
        await db.commit()
        got = await _stateful.get_replication(replication_id="rep-1", db=db, _=_PRINCIPAL)
        assert got.replication_id == "rep-1"

        with pytest.raises(HTTPException) as exc:
            await _stateful.get_replication(replication_id="nope", db=db, _=_PRINCIPAL)
        assert exc.value.status_code == 404

    async def test_promote_translates_service_success(self, db, monkeypatch):
        """promote_replica maps a service (True, msg) into an ActionResponse."""
        _use_service_double(monkeypatch, promote_replica=AsyncMock(return_value=(True, "promoted")))
        result = await _stateful.promote_replica(replication_id="rep-x", db=db, _=_PRINCIPAL)
        assert result.action == "promote"
        assert result.success is True
        assert result.message == "promoted"
        assert result.resource_id == "rep-x"

    async def test_promote_service_failure_400(self, db, monkeypatch):
        _use_service_double(monkeypatch, promote_replica=AsyncMock(return_value=(False, "not a replica")))
        with pytest.raises(HTTPException) as exc:
            await _stateful.promote_replica(replication_id="rep-x", db=db, _=_PRINCIPAL)
        assert exc.value.status_code == 400
        assert exc.value.detail == "not a replica"

    async def test_stop_translates_service_success(self, db, monkeypatch):
        _use_service_double(monkeypatch, stop_replication=AsyncMock(return_value=(True, "stopped")))
        result = await _stateful.stop_replication(replication_id="rep-y", db=db, _=_PRINCIPAL)
        assert result.action == "stop"
        assert result.success is True
        assert result.resource_id == "rep-y"

    async def test_verify_replication_sync_missing_404(self, db):
        with pytest.raises(HTTPException) as exc:
            await _stateful.verify_replication_sync(replication_id="ghost", db=db, _=_PRINCIPAL)
        assert exc.value.status_code == 404


class TestStatefulVerify:
    """Data-verification endpoint (api/stateful.py verify_data) — #12515."""

    async def test_verify_unknown_node_404(self, db):
        with pytest.raises(HTTPException) as exc:
            await _stateful.verify_data(
                request=DataVerifyRequest(node_id="ghost", service_type="redis"), db=db, _=_PRINCIPAL
            )
        assert exc.value.status_code == 404

    async def test_verify_non_redis_service_is_skipped(self, db):
        """Non-redis services short-circuit to a 'skipped' check (no infra call)."""
        await _insert_node(db, "n-vf", ip="10.0.0.99")
        result = await _stateful.verify_data(
            request=DataVerifyRequest(node_id="n-vf", service_type="postgres"), db=db, _=_PRINCIPAL
        )
        assert result.service_type == "postgres"
        assert result.is_healthy is True
        assert any(check["status"] == "skipped" for check in result.checks)
