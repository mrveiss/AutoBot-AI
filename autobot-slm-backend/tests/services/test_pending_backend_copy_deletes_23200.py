# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A dropped provider's backend key copy is recorded durably, deleted post-commit, and retried (#23200).

``services/pending_backend_copy_deletes.py`` is loaded by path. Rows are reached through its ``_insert_absent`` /
``_all`` / ``_remove`` seams, replaced here by an in-memory list (the package conftest stubs ``sqlalchemy`` and
``models``, which cannot run a query), the same way ``tests/test_slm_vault_double.py`` replaces the vault's.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_slm_vault_double import import_seams  # noqa: E402

_BACKEND = Path(__file__).parent.parent.parent
_UVC_KEY = "user_management.services.vault_client"


class _Row(SimpleNamespace):
    pass


class _Db:
    """Counts commits; ``added`` is what ``record_pending`` put in the session."""

    def __init__(self):
        self.added: list[_Row] = []
        self.commits = 0

    def add(self, row: _Row) -> None:
        self.added.append(row)

    async def commit(self) -> None:
        self.commits += 1


@pytest.fixture()
def env(monkeypatch):
    """The loaded module over an in-memory table, with a stubbed backend client."""
    client = sys.modules[_UVC_KEY]
    backend = AsyncMock(return_value=True)
    monkeypatch.setattr(client, "delete_backend_copy", backend, raising=False)
    monkeypatch.setattr(client, "is_configured", lambda: True, raising=False)
    spec = importlib.util.spec_from_file_location(
        "_pending_copy_deletes_under_test", _BACKEND / "services/pending_backend_copy_deletes.py"
    )
    mod = importlib.util.module_from_spec(spec)
    with import_seams():
        spec.loader.exec_module(mod)
    table: list[_Row] = []
    db = _Db()

    async def _insert_absent(_db, copy_id, provider_name, actor):  # the real one is ON CONFLICT DO NOTHING
        if all(r.copy_id != copy_id for r in [*table, *db.added]):
            db.added.append(_Row(copy_id=copy_id, provider_name=provider_name, actor=actor, attempts=0))

    async def _all(_db):
        return list(table)

    async def _remove(_db, row):
        table.remove(row)

    @asynccontextmanager
    async def _session():
        yield db

    real_insert = mod._insert_absent
    monkeypatch.setattr(mod, "_insert_absent", _insert_absent)
    monkeypatch.setattr(mod, "_all", _all)
    monkeypatch.setattr(mod, "_remove", _remove)
    monkeypatch.setitem(sys.modules, "services.database", SimpleNamespace(db_service=SimpleNamespace(session=_session)))
    audited = AsyncMock()  # the vault's audit entry for the delete (#23200): ``delete`` once it actually ran
    monkeypatch.setattr(mod, "slm_vault", SimpleNamespace(record_legacy_delete=audited, SERVICE_ACTOR="slm-backend"))
    monkeypatch.setattr(mod, "_audit_name", lambda provider: f"llm:provider:{provider}:api_key")
    return SimpleNamespace(
        mod=mod, client=client, backend=backend, table=table, db=db, audited=audited, real_insert=real_insert
    )


def _pending(env, copy_id: uuid.UUID) -> _Row:
    row = _Row(copy_id=str(copy_id), provider_name="gone", actor="admin", attempts=0)
    env.table.append(row)
    return row


def test_record_pending_adds_the_row_to_the_saves_session_and_never_commits_or_deletes(env):
    copy_id = uuid.uuid4()

    asyncio.run(env.mod.record_pending(env.db, copy_id, "gone", "admin"))

    assert [(r.copy_id, r.provider_name, r.actor) for r in env.db.added] == [(str(copy_id), "gone", "admin")]
    assert env.db.commits == 0
    env.backend.assert_not_called()


def test_recording_a_copy_already_pending_adds_no_second_row(env):
    copy_id = uuid.uuid4()
    _pending(env, copy_id)

    asyncio.run(env.mod.record_pending(env.db, copy_id, "gone", "admin"))

    assert env.db.added == []


def test_drain_deletes_the_copy_and_clears_its_row(env):
    copy_id = uuid.uuid4()
    _pending(env, copy_id)

    left = asyncio.run(env.mod.drain_pending())

    env.backend.assert_awaited_once_with(copy_id)
    assert left == 0 and env.table == []
    env.audited.assert_awaited_once_with("llm:provider:gone:api_key", "admin", store="main-backend")


def test_a_delete_whose_audit_cannot_be_stored_keeps_its_row_and_is_retried(env):
    copy_id = uuid.uuid4()
    row = _pending(env, copy_id)
    env.audited.side_effect = env.client.VaultClientError("audit store down")

    assert asyncio.run(env.mod.drain_pending()) == 1
    assert env.table == [row] and row.attempts == 1


def test_a_failed_delete_leaves_a_durable_row_with_the_error_type_only(env):
    copy_id = uuid.uuid4()
    row = _pending(env, copy_id)
    env.backend.side_effect = env.client.VaultClientError("body with sk-secret-value")

    left = asyncio.run(env.mod.drain_pending())

    assert left == 1 and env.table == [row]
    assert row.attempts == 1 and row.last_error == env.client.VaultClientError.__name__
    assert "sk-secret" not in repr(row.__dict__) and env.db.commits == 1


def test_the_retry_deletes_what_the_first_attempt_could_not_and_clears_the_row(env):
    copy_id = uuid.uuid4()
    _pending(env, copy_id)
    env.backend.side_effect = [env.client.VaultClientError("down"), True]

    first = asyncio.run(env.mod.drain_pending())
    second = asyncio.run(env.mod.drain_pending())

    assert (first, second) == (1, 0) and env.table == []
    assert env.backend.await_count == 2


def test_one_failing_copy_does_not_stop_the_next_one(env):
    first, second = uuid.uuid4(), uuid.uuid4()
    _pending(env, first)
    _pending(env, second)
    env.backend.side_effect = [env.client.VaultClientError("down"), True]

    left = asyncio.run(env.mod.drain_pending())

    assert left == 1 and [r.copy_id for r in env.table] == [str(first)]


def test_without_vault_credentials_the_rows_wait_and_no_call_is_made(env, monkeypatch):
    _pending(env, uuid.uuid4())
    monkeypatch.setattr(env.client, "is_configured", lambda: False, raising=False)

    left = asyncio.run(env.mod.drain_pending())

    assert left == 1 and len(env.table) == 1
    env.backend.assert_not_called()


def test_the_post_commit_step_never_turns_a_committed_save_into_a_failure(env, monkeypatch):
    monkeypatch.setattr(env.mod, "drain_pending", AsyncMock(side_effect=RuntimeError("db down")))

    asyncio.run(env.mod.drain_pending_quietly())  # does not raise


def test_the_worker_retries_on_the_registered_interval(env, monkeypatch):
    passes = AsyncMock()
    monkeypatch.setattr(env.mod, "drain_pending_quietly", passes)

    async def run() -> None:
        task = env.mod.start_pending_copy_delete_worker(interval=0)
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())

    assert passes.await_count >= 2
    assert env.mod.RETRY_INTERVAL_SECONDS == 60  # SLM_PENDING_COPY_DELETE_INTERVAL_SECONDS default


def test_a_timed_out_copy_does_not_stop_the_next_one_and_keeps_its_row(env):
    first, second = uuid.uuid4(), uuid.uuid4()
    row = _pending(env, first)
    _pending(env, second)
    env.backend.side_effect = [asyncio.TimeoutError(), True]

    left = asyncio.run(env.mod.drain_pending())

    assert left == 1 and [r.copy_id for r in env.table] == [str(first)]
    assert row.attempts == 1 and row.last_error == asyncio.TimeoutError.__name__ and env.backend.await_count == 2


def test_a_save_waits_only_its_budget_for_the_post_commit_pass(env, monkeypatch):
    async def stuck() -> int:
        await asyncio.sleep(3600)
        return 0

    monkeypatch.setattr(env.mod, "drain_pending", stuck)
    monkeypatch.setattr(env.mod, "SAVE_DRAIN_BUDGET_SECONDS", 0.01)

    asyncio.run(env.mod.drain_pending_quietly(bounded=True))  # returns once the budget is spent, never raises


def test_concurrent_bounded_saves_share_one_pass_and_a_finished_pass_is_not_reused(env, monkeypatch):
    started = []

    async def slow_pass() -> int:
        started.append(1)
        await asyncio.sleep(0.05)
        return 0

    monkeypatch.setattr(env.mod, "drain_pending", slow_pass)
    monkeypatch.setattr(env.mod, "_save_pass", None)

    async def run() -> None:
        await asyncio.gather(*(env.mod.drain_pending_quietly(bounded=True) for _ in range(3)))
        assert len(started) == 1  # three saves, one pass (their rows were recorded before it read the table)
        await env.mod.drain_pending_quietly(bounded=True)
        assert len(started) == 2  # the finished pass was replaced, not reused

    asyncio.run(run())


def test_a_row_recorded_after_the_live_pass_read_the_table_is_drained_by_the_follow_up_pass(env, monkeypatch):
    reads = []

    async def run() -> None:
        gate = asyncio.Event()
        real = env.mod.drain_pending

        async def paused_pass() -> int:
            reads.append(len(env.table))  # the table read happens first
            if len(reads) == 1:
                await gate.wait()  # the first pass is mid-flight, past its (empty) read
                return 0
            return await real()

        monkeypatch.setattr(env.mod, "drain_pending", paused_pass)
        monkeypatch.setattr(env.mod, "_save_pass", None)
        first = asyncio.create_task(env.mod.drain_pending_quietly(bounded=True))
        await asyncio.sleep(0.01)
        _pending(env, uuid.uuid4())  # recorded after the first pass read the (empty) table
        second = asyncio.create_task(env.mod.drain_pending_quietly(bounded=True))
        await asyncio.sleep(0.01)
        gate.set()
        await asyncio.gather(first, second)

    asyncio.run(run())

    assert reads == [0, 1] and env.table == []  # the follow-up pass saw the new row and deleted it


def test_a_pass_task_left_by_another_loop_is_replaced_not_awaited(env, monkeypatch):
    stale = SimpleNamespace(done=lambda: False, get_loop=lambda: object())  # a live-looking task of a dead loop
    monkeypatch.setattr(env.mod, "_save_pass", stale)
    monkeypatch.setattr(env.mod, "drain_pending", AsyncMock(return_value=0))

    asyncio.run(env.mod.drain_pending_quietly(bounded=True))

    env.mod.drain_pending.assert_awaited_once()
    assert env.mod._save_pass is None  # the replacement ran and cleared itself


def test_a_finishing_pass_leaves_a_replacement_task_in_place(env, monkeypatch):
    sentinel = SimpleNamespace(done=lambda: False)

    async def pass_that_is_replaced() -> int:
        monkeypatch.setattr(env.mod, "_save_pass", sentinel)  # another task took the slot while this one ran
        return 0

    monkeypatch.setattr(env.mod, "drain_pending", pass_that_is_replaced)

    asyncio.run(env.mod._save_pass_run())

    assert env.mod._save_pass is sentinel


@contextmanager
def _real_sqlalchemy():
    """The REAL ``sqlalchemy`` while the block runs (the SLM conftest stubs it); the stubs are put back after."""
    owned = lambda n: n == "sqlalchemy" or n.startswith("sqlalchemy.")  # noqa: E731
    saved = {n: m for n, m in sys.modules.items() if owned(n)}
    for name in saved:
        del sys.modules[name]
    try:
        yield
    finally:
        for name in [n for n in sys.modules if owned(n)]:
            del sys.modules[name]
        sys.modules.update(saved)


def test_the_recording_insert_is_one_conflict_safe_statement_that_never_commits(env, monkeypatch):
    """Two saves recording one copy must not both insert: the statement skips on a conflict instead of raising."""
    statements = []

    class _Capture:
        commits = 0

        async def execute(self, stmt):
            statements.append(stmt)

    with _real_sqlalchemy():
        from sqlalchemy import Column, Integer, String
        from sqlalchemy.dialects import postgresql
        from sqlalchemy.orm import declarative_base

        class _Model(declarative_base()):  # a real mapped table with the model's unique ``copy_id``
            __tablename__ = "slm_pending_backend_copy_deletes"
            id = Column(Integer, primary_key=True)
            copy_id = Column(String(36), unique=True, nullable=False)
            provider_name = Column(String(255), nullable=False)
            actor = Column(String(255))
            attempts = Column(Integer)

        monkeypatch.setattr(env.mod, "PendingBackendCopyDelete", _Model)
        asyncio.run(env.real_insert(_Capture(), str(uuid.uuid4()), "gone", "admin"))
        sql = str(statements[0].compile(dialect=postgresql.dialect()))

    assert len(statements) == 1 and _Capture.commits == 0
    assert "ON CONFLICT (copy_id) DO NOTHING" in sql
