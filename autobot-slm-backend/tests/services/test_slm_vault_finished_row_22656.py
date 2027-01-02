# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A vault write leaves an intent entry and, when its transaction ends, a finished one (#22656).

The vault's rows are in memory; the session is a real ``AsyncSession`` over in-memory SQLite, because the finished
entry hangs on that session's own events. ``rollback_audit`` runs for real, with only its database session and the
row constructor replaced, so a row read here is a row it would store.
"""

from __future__ import annotations

import asyncio
import sys
import types
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

_TESTS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(_TESTS), str(_TESTS / "api")]
from _real_orm_import import real_modules_swapped  # noqa: E402
from test_slm_vault_double import install  # noqa: E402

from services import rollback_audit  # noqa: E402

with real_modules_swapped():
    from sqlalchemy import Column, Integer, MetaData, Table, event, text
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import registry

_NAME, _VALUE = "hf_token", "first-value-0123"  # pragma: allowlist secret


@pytest.fixture
def real_orm():
    """The real SQLAlchemy for the whole test: the writer imports the event API when it is called."""
    with real_modules_swapped():
        yield


@pytest_asyncio.fixture
async def db(real_orm):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine
    session = AsyncSession(engine)
    yield session
    await session.close()
    await engine.dispose()


@pytest.fixture
def trail(real_orm, monkeypatch):
    """The stored audit rows, and the real vault module writing them through the real ``rollback_audit``."""
    state = SimpleNamespace(rows=[], down=False, cancelled=False)

    @asynccontextmanager
    async def get_slm_session():
        if state.down:
            raise OSError("database down")
        if state.cancelled:
            raise asyncio.CancelledError
        yield SimpleNamespace(add=state.rows.append)

    vault = install(monkeypatch).module
    database = types.ModuleType("user_management.database")
    database.get_slm_session = get_slm_session
    monkeypatch.setitem(sys.modules, "user_management.database", database)
    rows = types.ModuleType("autobot_shared.user_management.audit_rows")
    rows.audit_row = lambda **fields: SimpleNamespace(**fields)
    monkeypatch.setitem(sys.modules, "autobot_shared.user_management.audit_rows", rows)
    for name in ("record_attempt", "record_audit_step", "AuditRowUnavailable"):
        monkeypatch.setattr(vault, name, getattr(rollback_audit, name))
    state.vault = vault
    return state


async def _write(trail, db) -> None:
    await db.execute(text("SELECT 1"))  # the vault's own reads open the transaction; the double's are in memory
    kind = "system-secret"  # pragma: allowlist secret -- a kind of secret, not a value
    await trail.vault.set_secret(db, _NAME, _VALUE, secret_type=kind, actor="admin-1")


def _seen(trail) -> list[tuple[str, str]]:
    return [(row.details["phase"], row.outcome) for row in trail.rows]


def _lose_the_connection_at_commit(db) -> None:
    def lost(_connection) -> None:
        raise RuntimeError("connection lost")

    event.listen(db.bind.sync_engine, "commit", lost)


class _Row:
    """A row of a table nobody created, so the database refuses it."""


async def test_a_committed_write_leaves_an_intent_and_a_successful_finished_row(trail, db) -> None:
    await _write(trail, db)
    assert _seen(trail) == [("intent", "attempted")], "nothing claims success before the commit"
    await db.commit()
    assert _seen(trail) == [("intent", "attempted"), ("finished", "success")]
    intent, finished = trail.rows
    assert finished.details["attempt_id"] == intent.event_id
    assert (finished.resource, finished.actor, finished.details["operation"]) == (_NAME, "admin-1", "set")
    assert _VALUE not in repr(trail.rows)


async def test_a_write_whose_commit_fails_leaves_an_intent_and_a_failed_finished_row(trail, db) -> None:
    """The commit's own flush is refused, so no COMMIT was sent: the write is known to have failed."""
    registry().map_imperatively(_Row, Table("never_created", MetaData(), Column("id", Integer, primary_key=True)))
    await _write(trail, db)
    db.add(_Row())
    with pytest.raises(OperationalError):
        await db.commit()
    await db.rollback()
    assert _seen(trail) == [("intent", "attempted"), ("finished", "failed")]
    assert trail.rows[1].details["attempt_id"] == trail.rows[0].event_id


async def test_a_connection_lost_during_the_commit_is_an_unknown_end_not_a_failure(trail, db) -> None:
    await _write(trail, db)
    _lose_the_connection_at_commit(db)
    with pytest.raises(RuntimeError):
        await db.commit()
    await db.rollback()
    assert _seen(trail) == [("intent", "attempted"), ("finished", "error")]


async def test_a_cancelled_finish_names_every_unconfirmed_attempt_and_stays_cancelled(trail, db, caplog) -> None:
    await _write(trail, db)
    await trail.vault.delete_secret(db, _NAME, actor="admin-2")
    trail.cancelled = True
    with caplog.at_level("ERROR"), pytest.raises(asyncio.CancelledError):
        await db.commit()
    assert caplog.text.count("reads as unconfirmed") == 2
    assert all(row.event_id in caplog.text for row in trail.rows) and _VALUE not in caplog.text


async def test_a_session_closed_without_a_commit_is_a_failed_write(trail, db) -> None:
    await _write(trail, db)
    await db.close()
    assert _seen(trail)[-1] == ("finished", "failed")


async def test_a_released_savepoint_is_not_the_commit(trail, db) -> None:
    await _write(trail, db)
    async with db.begin_nested():
        await db.execute(text("SELECT 1"))
    assert len(trail.rows) == 1, "a savepoint ends nothing"
    await db.rollback()
    assert _seen(trail)[-1] == ("finished", "failed")


async def test_every_write_of_one_transaction_is_finished_once(trail, db) -> None:
    await _write(trail, db)
    await trail.vault.delete_secret(db, _NAME, actor="admin-2")
    await db.commit()
    await db.execute(text("SELECT 1"))
    await db.rollback()  # a later transaction on the same session says nothing about the earlier writes
    assert _seen(trail) == [("intent", "attempted")] * 2 + [("finished", "success")] * 2


async def test_a_finished_row_that_cannot_be_stored_leaves_the_intent_unconfirmed(trail, db, caplog) -> None:
    await _write(trail, db)
    trail.down = True
    with caplog.at_level("ERROR"):
        await db.commit()
    assert _seen(trail) == [("intent", "attempted")]
    assert "reads as unconfirmed" in caplog.text and _VALUE not in caplog.text


async def test_an_intent_that_cannot_be_stored_refuses_the_write(trail, db) -> None:
    trail.down = True
    with pytest.raises(trail.vault.SlmVaultError):
        await _write(trail, db)
    trail.down = False
    await db.rollback()
    assert trail.rows == []


async def test_a_copy_that_is_already_gone_is_one_finished_row(trail) -> None:
    await trail.vault.record_legacy_delete(_NAME, "admin-1", db=None, store="main-backend")
    assert _seen(trail) == [("finished", "success")]
