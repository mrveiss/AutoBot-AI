# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every agent-terminal test starts with an empty learned-rule set (#16840)."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from llc.services.workspace_lease import session_workspace_path
from services.agent_terminal import session_workspace, workspace_fence
from services.command_line_risk import reset_shared_approval_manager
from testkit.agent_terminal_workspace import config_for
from user_management import platform_admin


@pytest.fixture(autouse=True)
def _fresh_learned_rules():
    reset_shared_approval_manager()
    yield
    reset_shared_approval_manager()


@pytest_asyncio.fixture(autouse=True)
async def _no_holders():
    """No holder or heartbeat of one test outlives it (a beat is a task on that test's loop)."""
    session_workspace._holders.clear()
    session_workspace._generations.clear()
    session_workspace._pending_release.clear()
    workspace_fence._shells.clear()
    workspace_fence._runs.clear()
    yield
    beats = [
        *session_workspace._heartbeats.values(),
        *session_workspace._retries.values(),
        *session_workspace._unscoped_retries.values(),
    ]
    for beat in beats:
        beat.cancel()
    await asyncio.gather(*beats, return_exceptions=True)
    session_workspace._heartbeats.clear()
    session_workspace._retries.clear()
    session_workspace._unscoped_retries.clear()
    session_workspace._pending_unscoped.clear()
    session_workspace._pending_release.clear()
    session_workspace._holders.clear()
    session_workspace._generations.clear()
    workspace_fence._shells.clear()
    workspace_fence._runs.clear()


@pytest.fixture
def pty_manager(monkeypatch):
    """The PTY manager, recording the cwd each shell is started in."""
    from api import terminal_handlers, terminal_workspace  # only the tests that start a shell need the terminal API

    manager = MagicMock()
    manager.get_session.return_value = None
    manager.create_session.return_value = MagicMock()
    for module in (session_workspace, terminal_handlers, terminal_workspace):
        monkeypatch.setattr(module, "simple_pty_manager", manager)
    return manager


@pytest.fixture
def leasing(monkeypatch, tmp_path):
    """A configured workspaces root and a lease taker that answers with the real session directory."""
    root = tmp_path / "workspaces"
    monkeypatch.setattr(session_workspace, "config", config_for(root))
    db = MagicMock()
    db.commit = AsyncMock()

    @asynccontextmanager
    async def _db():
        yield db

    monkeypatch.setattr(session_workspace, "get_async_session_factory", lambda: _db)
    monkeypatch.setattr(platform_admin, "get_async_session_factory", lambda: _db)  # the live admin read (#23133)
    taken = AsyncMock(
        side_effect=lambda _db, company_id, owner, root, holder, renew_only=False, generation=None: SimpleNamespace(
            path=session_workspace_path(root, company_id, owner), generation=1
        )
    )
    monkeypatch.setattr(session_workspace, "acquire_session_workspace", taken)
    released = AsyncMock()
    monkeypatch.setattr(session_workspace, "release_holder", released)
    return SimpleNamespace(root=root.resolve(), taken=taken, released=released, db=db)
