# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An agent command from a chat runs in the chat's company workspace, never the installation root (#23105)."""

import os
import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from constants.path_constants import PATH
from security.session_owner_errors import SessionOwnerUnreadable
from services import simple_pty
from services.agent_terminal import session_workspace
from services.agent_terminal.command_executor import CommandExecutor
from services.agent_terminal.models import AgentTerminalSession
from services.agent_terminal.session_manager import SessionManager
from services.agent_terminal.session_workspace import REFUSAL_KEY, WORKSPACE_KEY
from services.command_approval_manager import AgentRole

COMPANY = str(uuid.uuid4())


class _Chats:
    def __init__(self, company):
        self._company = company

    async def get_session_company(self, session_id):
        if isinstance(self._company, Exception):
            raise self._company
        return self._company


@pytest.fixture
def pty_manager(monkeypatch):
    """The PTY manager, recording the cwd each shell is started in."""
    manager = MagicMock()
    manager.get_session.return_value = None
    manager.create_session.return_value = MagicMock()
    monkeypatch.setattr(simple_pty, "simple_pty_manager", manager)
    return manager


def _leased(monkeypatch, path):
    """Stand in for the company's live workspace lease (the one the lease module answers with)."""

    @asynccontextmanager
    async def _db():
        yield object()

    monkeypatch.setattr(session_workspace, "get_async_session_factory", lambda: _db)
    answer = AsyncMock(return_value=path)
    monkeypatch.setattr(session_workspace, "company_workspace_path", answer)
    return answer


@pytest.mark.asyncio
async def test_a_company_chat_starts_its_shell_in_the_company_workspace(monkeypatch, tmp_path, pty_manager):
    leased = _leased(monkeypatch, str(tmp_path))
    manager = SessionManager(chat_history_manager=_Chats(COMPANY))
    metadata: dict = {}

    pty_id = await manager._setup_pty_for_session("s-1", "conv-1", "alice", metadata)

    assert pty_id == "conv-1"
    assert leased.await_args.args[1] == uuid.UUID(COMPANY)
    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == os.path.realpath(str(tmp_path))
    assert metadata[WORKSPACE_KEY] == os.path.realpath(str(tmp_path))


@pytest.mark.asyncio
@pytest.mark.parametrize("company", [None, "", SessionOwnerUnreadable("conv-1")])
async def test_a_chat_with_no_readable_company_gets_no_shell_and_never_the_install_root(
    monkeypatch, tmp_path, pty_manager, company
):
    _leased(monkeypatch, str(tmp_path))
    metadata: dict = {}

    pty_id = await SessionManager(chat_history_manager=_Chats(company))._setup_pty_for_session(
        "s-1", "conv-1", "alice", metadata
    )

    assert pty_id is None
    pty_manager.create_session.assert_not_called()
    assert metadata[REFUSAL_KEY].startswith("command not run: ")
    assert WORKSPACE_KEY not in metadata


@pytest.mark.asyncio
async def test_a_company_with_no_live_workspace_is_refused_with_a_reason(monkeypatch, pty_manager):
    _leased(monkeypatch, None)
    metadata: dict = {}

    pty_id = await SessionManager(chat_history_manager=_Chats(COMPANY))._setup_pty_for_session(
        "s-1", "conv-1", None, metadata
    )

    assert pty_id is None and "no live workspace" in metadata[REFUSAL_KEY]
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_a_workspace_that_is_the_installation_root_is_refused(monkeypatch, pty_manager):
    _leased(monkeypatch, str(PATH.PROJECT_ROOT))
    metadata: dict = {}

    pty_id = await SessionManager(chat_history_manager=_Chats(COMPANY))._setup_pty_for_session(
        "s-1", "conv-1", None, metadata
    )

    assert pty_id is None and "installation root" in metadata[REFUSAL_KEY]
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_a_caller_supplied_workspace_in_metadata_is_never_trusted(monkeypatch, pty_manager):
    _leased(monkeypatch, None)
    manager = SessionManager(chat_history_manager=_Chats(COMPANY))
    manager._owner_for = AsyncMock(return_value="alice")
    manager._restore_pending_approval = AsyncMock()

    session = await manager.create_session(
        agent_id="a", agent_role=AgentRole.CHAT_AGENT, conversation_id="conv-1", metadata={WORKSPACE_KEY: "/"}
    )

    assert WORKSPACE_KEY not in session.metadata and session.pty_session_id is None
    pty_manager.create_session.assert_not_called()


def _session(metadata):
    return AgentTerminalSession(
        session_id="s-1", agent_id="a", agent_role=AgentRole.CHAT_AGENT, pty_session_id="conv-1", metadata=metadata
    )


def test_a_stale_shell_is_recreated_in_the_workspace_it_was_started_in(pty_manager):
    pty_manager.get_session.return_value = None

    CommandExecutor()._live_pty(_session({WORKSPACE_KEY: "/ws/company-a"}))

    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == "/ws/company-a"


def test_a_stale_shell_with_no_workspace_is_not_recreated_in_the_install_root(pty_manager):
    pty_manager.get_session.return_value = None

    assert CommandExecutor()._live_pty(_session({})) is None
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_a_refused_session_tells_the_agent_why_its_command_did_not_run(pty_manager):
    result = await CommandExecutor()._run_typed(
        _session({REFUSAL_KEY: "command not run: the chat belongs to no company, so it has no workspace"}),
        "touch x",
        "touch x",
        1.0,
    )

    assert result["status"] == "error" and "belongs to no company" in result["stderr"]
