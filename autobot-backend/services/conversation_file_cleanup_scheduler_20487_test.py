# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The removal of a deleted conversation file is proposed when it comes due, on a schedule (#20487).

Real SQLite, schema and directory, and the real proposer; only the approval DB session is a fake.
"""

import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from autobot_shared.env_registry import REGISTRY as ENV_REGISTRY
from autobot_shared.eventually import eventually
from conversation_file_manager import ConversationFileManager
from services import conversation_file_cleanup_scheduler as mod
from testkit.fake_approval_session import ApprovalClaimSession


@pytest.fixture
async def manager(tmp_path):
    mgr = ConversationFileManager(storage_dir=tmp_path / "storage", db_path=tmp_path / "files.db")
    mgr._initialize_schema()
    mgr._invalidate_session_cache = AsyncMock()
    return mgr


@pytest.fixture
def approvals(monkeypatch):
    """The session every sweep writes its proposal to."""
    session = ApprovalClaimSession()

    @contextlib.asynccontextmanager
    async def opened():
        yield session

    monkeypatch.setattr("user_management.database.get_async_session_factory", lambda: opened)
    monkeypatch.setattr("services.scheduler_toggles.is_scheduler_enabled", AsyncMock(return_value=True))
    return session


async def _deleted_file(manager):
    stored = await manager.add_file("s1", b"bytes", "a.txt", uploaded_by="u")
    await manager.delete_file("s1", stored["file_id"])
    return stored


async def _comes_due(manager):
    conn = await manager._get_async_db_connection()
    try:
        await conn.execute("UPDATE file_cleanup_queue SET scheduled_deletion_time = datetime('now', '-1 day')")
        await conn.commit()
    finally:
        await conn.close()


def _app(manager):
    return SimpleNamespace(state=SimpleNamespace(conversation_file_manager=manager))


@pytest.mark.asyncio
async def test_an_entry_is_proposed_once_it_is_due_and_nothing_is_removed(manager, approvals):
    stored = await _deleted_file(manager)
    scheduler = mod.ConversationFileCleanupScheduler(_app(manager), poll_interval=60)

    await scheduler._tick()
    assert approvals.approval is None, "its retention time has not passed"

    await _comes_due(manager)
    await scheduler._tick()
    assert (approvals.approval.status, approvals.approval.context["file_id"]) == ("pending", stored["file_id"])
    assert (manager.storage_dir / "sessions" / "s1" / stored["stored_filename"]).exists()


@pytest.mark.asyncio
async def test_the_started_loop_proposes_without_a_deletion_or_a_restart(manager, approvals, monkeypatch):
    await _deleted_file(manager)
    monkeypatch.setattr(mod.ConversationFileCleanupScheduler.__init__, "__defaults__", (0.01,))
    app = _app(manager)
    await mod.start_conversation_file_cleanup_scheduler(app)
    scheduler = app.state.conversation_file_cleanup_scheduler
    await _comes_due(manager)
    await eventually(lambda: approvals.approval is not None, watch=scheduler._task)
    await mod.stop_conversation_file_cleanup_scheduler(app)
    assert approvals.approval.status == "pending" and not scheduler.is_running


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["turned off by an admin", "the file store is not ready"])
async def test_a_tick_that_may_not_run_proposes_nothing(manager, approvals, monkeypatch, why):
    await _deleted_file(manager)
    await _comes_due(manager)
    if why == "turned off by an admin":
        monkeypatch.setattr("services.scheduler_toggles.is_scheduler_enabled", AsyncMock(return_value=False))
        app = _app(manager)
    else:
        app = _app(None)
    await mod.ConversationFileCleanupScheduler(app, poll_interval=60)._tick()
    assert approvals.approval is None


def test_the_interval_is_an_env_backed_registered_constant():
    spec = ENV_REGISTRY["AUTOBOT_CONVERSATION_FILE_CLEANUP_PROPOSAL_INTERVAL_S"]
    assert mod.CLEANUP_PROPOSAL_INTERVAL_S >= spec.range[0]
