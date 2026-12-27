# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The database guard on ``audit_logs`` against a real PostgreSQL (#22004).

Revision 141 installs triggers that refuse nothing by themselves; a clean verification of the whole chain
puts them into effect. The SLM's database runs the same SQL: its gate (``slm-migration-gate.yml``) checks it
there. That the guard is off after the migration is what lets ``test_audit_chain.py`` tamper with rows.
"""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import tests.migrations.test_audit_chain as chain
from tests.migrations.conftest import requires_postgres, run_alembic

pytestmark = [pytest.mark.migration_gate, requires_postgres]

# The fixtures of the chain tests: a migrated database, and one whose published state is in a Redis stand-in.
chain_env = chain.chain_env
migrated = chain.migrated
published = chain.published

_BEFORE_GUARD = "20261226_140"
_INSTALLED = "SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal AND tgname LIKE '%guard%'"
_TEXT = "'changed'"
#: A new value for every column the hash covers, as SQL.
_HASHED = {
    "id": "gen_random_uuid()",
    "chain_seq": "chain_seq + 100",
    "created_at": "now()",
    "category": _TEXT,
    "actor": _TEXT,
    "action": _TEXT,
    "resource_type": _TEXT,
    "resource_ref": _TEXT,
    "resource_id": "gen_random_uuid()",
    "outcome": _TEXT,
    "details": "jsonb_build_object('n', 2)",
    "ip_address": _TEXT,
    "user_agent": _TEXT,
    "session_id": _TEXT,
    "org_ref": _TEXT,
}
_OTHER_REFUSED = (
    "UPDATE audit_logs SET details = jsonb_build_object('n', 1.0)",  # equal to 1 in jsonb, with another hash
    "UPDATE audit_logs SET row_hash = 'x'",
    "UPDATE audit_logs SET user_id = gen_random_uuid()",
    "UPDATE audit_logs SET user_id = NULL, actor = 'changed'",
    "DELETE FROM audit_logs",
    "TRUNCATE audit_logs",
    "TRUNCATE users CASCADE",
    "INSERT INTO audit_logs (id, action, resource_type, outcome, details) "
    "VALUES (gen_random_uuid(), 'sneaky', 'x', 'success', '{}')",
    "INSERT INTO audit_logs (id, action, resource_type, outcome, details, chain_seq) "
    "VALUES (gen_random_uuid(), 'sneaky', 'x', 'success', '{}', 1000)",
    "INSERT INTO audit_logs (id, action, resource_type, outcome, details, chain_seq, row_hash, row_mac) "
    "VALUES (gen_random_uuid(), 'sneaky', 'x', 'success', '{}', 1000, 'no digest', repeat('0', 64))",
    "UPDATE audit_chain_anchors SET kind = 'off' WHERE kind = 'guard'",
    "DELETE FROM audit_chain_anchors WHERE kind = 'guard'",
    "TRUNCATE audit_chain_anchors",
    "INSERT INTO audit_chain_anchors (kind, seq, hash, mac, key_id, pre_chain_count) "
    "VALUES ('genesis', 1, 'x', 'x', 'x', 0)",
)


async def _switch_on(sessions, monkeypatch):
    """Verify the chain and hand the clean report to ``ensure_on``, on this test's database."""
    from services.audit import db_guard

    _use_sessions(sessions, monkeypatch)
    report = await chain._verify()
    assert report.ok
    before = await _guard_rows(sessions)
    switched = await db_guard.ensure_on(report)
    assert switched == (await _guard_rows(sessions) != before), "the second verification depends on this answer"
    return report


def _use_sessions(sessions, monkeypatch) -> None:
    from services.audit import db_guard

    monkeypatch.setattr(db_guard, "db_session_context", sessions.begin)


async def _guard_rows(sessions) -> list[int]:
    async with sessions() as session:
        rows = await session.execute(text("SELECT seq FROM audit_chain_anchors WHERE kind = 'guard'"))
        return list(rows.scalars())


async def _assert_refused(sessions, statement: str) -> None:
    with pytest.raises(DBAPIError) as raised:
        await chain._exec(sessions, statement)
    assert "is refused" in str(raised.value), statement


async def test_once_on_the_database_refuses_every_change_and_still_takes_chained_rows(migrated, monkeypatch) -> None:
    from autobot_shared.audit_chain import COVERED_FIELDS

    sessions, _ = migrated
    assert set(_HASHED) == set(COVERED_FIELDS)
    await chain._insert(sessions, 3)
    report = await _switch_on(sessions, monkeypatch)
    assert await _guard_rows(sessions) == [report.head_seq] == [3]
    before = await chain._rows_with_versions(sessions)
    for column, value in _HASHED.items():
        await _assert_refused(sessions, f"UPDATE audit_logs SET {column} = {value} WHERE chain_seq = 2")
    for statement in _OTHER_REFUSED:
        await _assert_refused(sessions, statement)
    assert await chain._rows_with_versions(sessions) == before
    await chain._insert(sessions, 2)
    report = await chain._verify()
    assert report.ok and report.head_seq == 5


async def test_a_temporary_table_of_the_same_name_does_not_hide_the_guard(migrated, monkeypatch) -> None:
    sessions, _ = migrated
    await chain._insert(sessions, 1)
    await _switch_on(sessions, monkeypatch)
    with pytest.raises(DBAPIError, match="is refused"):
        async with sessions.begin() as session:
            await session.execute(text("CREATE TEMP TABLE audit_chain_anchors (kind text)"))
            await session.execute(text("DELETE FROM audit_logs"))


async def test_deleting_a_user_and_an_organisation_still_works(migrated, monkeypatch) -> None:
    from user_management.models.organization import Organization

    sessions, _ = migrated
    user_id = uuid.uuid4()
    await chain._exec(
        sessions,
        "INSERT INTO users (id, email, username, is_active, is_verified, mfa_enabled, is_platform_admin) "
        "VALUES (:i, 'g@example.test', 'guarduser', true, true, false, false)",
        i=user_id,
    )
    async with sessions.begin() as session:
        org = Organization(name="Guard Org", slug="guard-org")
        session.add(org)
        await session.flush()
        org_id = org.id
    await chain._insert(sessions, 2, user_id=user_id, org_id=org_id, actor=str(user_id))
    await _switch_on(sessions, monkeypatch)
    await chain._exec(sessions, "DELETE FROM users WHERE id = :i", i=user_id)
    await chain._exec(sessions, "DELETE FROM organizations WHERE id = :i", i=org_id)
    linked = "SELECT count(*) FROM audit_logs WHERE user_id IS NOT NULL OR org_id IS NOT NULL"
    assert await chain._scalar(sessions, linked) == 0
    report = await chain._verify()
    assert report.ok and report.rows_checked == 2


async def test_only_a_clean_full_run_with_a_matching_tail_switches_the_guard_on(published, monkeypatch) -> None:
    from services.audit import chain_watch

    sessions, _ = published
    _use_sessions(sessions, monkeypatch)
    await chain._insert(sessions, 3)
    assert (await chain_watch.verify_scheduled(full=True)).tail_check == "rebuilt"
    assert (await chain_watch.verify_scheduled()).from_seq == 4
    assert await _guard_rows(sessions) == []
    assert (await chain_watch.verify_scheduled(full=True)).tail_check == "matched"
    assert await _guard_rows(sessions) == [3]
    await chain._insert(sessions, 1)
    await chain_watch.verify_scheduled(full=True)
    assert await _guard_rows(sessions) == [3], "the guard is recorded once"


async def test_a_guard_before_the_first_entry_is_refused_so_that_entries_can_still_be_written(migrated) -> None:
    sessions, _ = migrated
    with pytest.raises(DBAPIError, match="before the chain has its genesis"):
        await chain._exec(
            sessions,
            "INSERT INTO audit_chain_anchors (kind, seq, hash, mac, key_id, pre_chain_count) "
            "VALUES ('guard', 0, 'x', 'x', 'x', 0)",
        )
    assert await _guard_rows(sessions) == []
    await chain._insert(sessions, 1)
    assert (await chain._verify()).ok


async def test_a_disabled_trigger_keeps_the_guard_off_and_is_recorded_each_time(published, monkeypatch) -> None:
    from services.audit import db_guard

    sessions, events = published
    await chain._insert(sessions, 1)
    alter = "ALTER TABLE audit_logs {} TRIGGER audit_logs_guard_truncate"
    await chain._exec(sessions, alter.format("DISABLE"))
    await _switch_on(sessions, monkeypatch)
    assert await _guard_rows(sessions) == []
    events.assert_awaited_once()  # its row is the second of the chain
    await chain._exec(sessions, alter.format("ENABLE"))
    await _switch_on(sessions, monkeypatch)
    assert await _guard_rows(sessions) == [2]
    await chain._exec(sessions, alter.format("DISABLE"))
    await _switch_on(sessions, monkeypatch)
    await db_guard.check()
    assert events.await_count == 3, "a full run looks whether or not it counts as a success"
    for call in events.await_args_list:
        assert call.args[0].action == "audit.guard_missing"
        assert call.args[0].metadata == {"missing_or_disabled": ["audit_logs_guard_truncate"]}


async def test_the_migration_changes_no_row_and_can_run_again(fresh_db_url, chain_env) -> None:
    from autobot_shared.audit_chain_guard import INSTALL_STATEMENTS, TRIGGERS

    assert run_alembic(["upgrade", _BEFORE_GUARD], fresh_db_url).returncode == 0
    engine = create_async_engine(fresh_db_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    await chain._insert(sessions, 3)
    before = await chain._rows_with_versions(sessions)
    assert run_alembic(["upgrade", "head"], fresh_db_url).returncode == 0
    for statement in INSTALL_STATEMENTS:
        await chain._exec(sessions, statement)
    assert await chain._rows_with_versions(sessions) == before
    assert await chain._scalar(sessions, _INSTALLED) == len(TRIGGERS)
    await engine.dispose()


async def test_a_rollback_leaves_the_guard_on_and_upgrading_again_works(migrated, fresh_db_url, monkeypatch) -> None:
    from autobot_shared.audit_chain_guard import TRIGGERS

    sessions, _ = migrated
    await chain._insert(sessions, 2)
    await _switch_on(sessions, monkeypatch)
    before = await chain._rows_with_versions(sessions)
    assert run_alembic(["downgrade", _BEFORE_GUARD], fresh_db_url).returncode == 0
    await _assert_refused(sessions, "DELETE FROM audit_logs")
    again = run_alembic(["upgrade", "head"], fresh_db_url)
    assert again.returncode == 0, again.stderr
    assert await chain._scalar(sessions, _INSTALLED) == len(TRIGGERS)
    assert await _guard_rows(sessions) == [2]
    await _assert_refused(sessions, "DELETE FROM audit_logs")
    assert await chain._rows_with_versions(sessions) == before
