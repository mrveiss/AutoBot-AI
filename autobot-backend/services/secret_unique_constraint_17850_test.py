# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The app-side triggers of the secrets uniqueness constraint (#17850); the DDL itself runs in the migration tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from services import secret_duplicate_cleanup_action as action
from services import secret_unique_constraint as unique

_ID = "11111111-1111-1111-1111-111111111111"


def _approval():
    return SimpleNamespace(
        id="ap", decided_by_user="admin", context={"survivor_id": _ID, "removal_ids": []}, status="approved"
    )


@pytest.mark.asyncio
async def test_the_executor_triggers_the_ensure_after_its_removals(monkeypatch):
    ensure = AsyncMock()
    monkeypatch.setattr(action, "ensure_after_duplicate_removal", ensure)
    monkeypatch.setattr(action, "_review_of", AsyncMock(return_value=SimpleNamespace(removals=[], survivor_id=_ID)))
    monkeypatch.setattr(action, "add_system_comment", AsyncMock())
    session = AsyncMock()
    await action.execute_secret_duplicate_cleanup(_approval(), session)
    ensure.assert_awaited_once_with(session)


class _ExpiringApproval:
    """Like an ORM row after ``session.rollback()``: its attributes raise until the session refreshes it."""

    def __init__(self):
        self.expired = False
        self._id = "ap"
        self.context = {"survivor_id": _ID, "removal_ids": []}

    @property
    def id(self):
        if self.expired:
            raise RuntimeError("MissingGreenlet: attribute access on an expired instance")
        return self._id


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["InsufficientPrivilege", "OperationalError"])
async def test_a_failed_ensure_rolls_back_yet_the_summary_comment_is_written(monkeypatch, failure):
    import services.secret_duplicates as dup

    approval, comments = _ExpiringApproval(), []

    async def rollback():
        approval.expired = True

    async def refresh(obj):
        obj.expired = False

    session = MagicMock(
        connection=AsyncMock(side_effect=type(failure, (Exception,), {})("ddl refused")),
        rollback=rollback,
        refresh=refresh,
        add=comments.append,
        commit=AsyncMock(),
    )
    monkeypatch.setattr(dup, "find_duplicate_groups", AsyncMock(return_value=[]))
    monkeypatch.setattr(action, "_review_of", AsyncMock(return_value=SimpleNamespace(removals=[], survivor_id=_ID)))
    await action.execute_secret_duplicate_cleanup(approval, session)
    assert approval.expired is False and len(comments) == 1
    assert comments[0].approval_id == "ap" and "Secret duplicate cleanup" in comments[0].body


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining, ensured", [([object()], 0), ([], 1)])
async def test_the_post_removal_hook_ensures_only_when_no_group_remains(monkeypatch, remaining, ensured):
    import services.secret_duplicates as dup

    ensure = AsyncMock(return_value="created")
    monkeypatch.setattr(dup, "find_duplicate_groups", AsyncMock(return_value=remaining))
    monkeypatch.setattr(unique, "ensure_constraint_in", ensure)
    await unique.ensure_after_duplicate_removal(MagicMock())
    assert ensure.await_count == ensured


@pytest.mark.asyncio
async def test_a_failed_ensure_is_logged_by_type_only_and_never_raised(caplog):
    session = MagicMock(connection=AsyncMock(side_effect=ValueError("secret-name-xyz")), rollback=AsyncMock())
    assert await unique.ensure_constraint_in(session) is None
    assert "ValueError" in caplog.text and "secret-name-xyz" not in caplog.text


@pytest.mark.asyncio
async def test_the_startup_check_never_raises(monkeypatch):
    import user_management.database as database

    monkeypatch.setattr(database, "get_async_session_factory", MagicMock(side_effect=RuntimeError("down")))
    await unique.ensure_secret_unique_at_startup()


def _startup_session(monkeypatch, bind):
    """The session the startup check opens, whose connection runs the real ensure against ``bind``."""
    import user_management.database as database

    connection = MagicMock(run_sync=AsyncMock(side_effect=lambda ensure: ensure(bind)))
    session = MagicMock(connection=AsyncMock(return_value=connection), commit=AsyncMock(), rollback=AsyncMock())
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(database, "get_async_session_factory", lambda: lambda: session)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dialect, present, groups, level, text",
    [
        ("sqlite", False, 0, "INFO", "not applicable here"),
        ("postgresql", True, 0, "INFO", "already in place"),
        ("postgresql", False, 0, "INFO", "applied at startup"),
        ("postgresql", False, 2, "WARNING", "2 duplicated"),
    ],
    ids=["skipped", "exists", "created", "pending"],
)
async def test_startup_says_which_outcome_it_was(monkeypatch, caplog, dialect, present, groups, level, text):
    """#21975: every outcome leaves one line that names it, so silence never stands for "already there"."""
    import migrations.secret_unique as migration

    bind = MagicMock()
    bind.dialect.name = dialect
    bind.execute.return_value.scalar_one.return_value = groups
    monkeypatch.setattr(migration.sa, "inspect", lambda _bind: MagicMock(has_table=lambda _table: True))
    monkeypatch.setattr(migration, "has_constraint", lambda _bind: present)
    _startup_session(monkeypatch, bind)

    with caplog.at_level("INFO", logger=unique.logger.name):
        await unique.ensure_secret_unique_at_startup()

    assert [r.levelname for r in caplog.records if text in r.getMessage()] == [level]
    assert not [r for r in caplog.records if "failed" in r.getMessage() or "not ensured" in r.getMessage()]
