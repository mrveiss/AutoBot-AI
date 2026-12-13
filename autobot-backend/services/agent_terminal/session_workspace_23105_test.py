# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An agent command from a chat runs in the chat's company workspace, never the installation root (#23105)."""

import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from constants.path_constants import PATH
from security.session_owner_errors import SessionOwnerUnreadable
from services import simple_pty
from services.agent_terminal import session_workspace
from services.agent_terminal.command_executor import CommandExecutor
from services.agent_terminal.models import REFUSAL_KEY, WORKSPACE_KEY, AgentTerminalSession
from services.agent_terminal.session_manager import SessionManager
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
    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == str(tmp_path.resolve())
    assert metadata[WORKSPACE_KEY] == str(tmp_path.resolve())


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


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [lambda: str(PATH.PROJECT_ROOT) + "/company-a", lambda: str(PATH.PROJECT_ROOT.parent)])
async def test_a_workspace_inside_or_above_the_installation_root_is_refused(monkeypatch, pty_manager, path):
    _leased(monkeypatch, path())
    metadata: dict = {}

    pty_id = await SessionManager(chat_history_manager=_Chats(COMPANY))._setup_pty_for_session(
        "s-1", "conv-1", None, metadata
    )

    assert pty_id is None and "overlaps the installation root" in metadata[REFUSAL_KEY]
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_a_stale_shell_is_recreated_in_the_workspace_resolved_now(monkeypatch, tmp_path, pty_manager):
    _leased(monkeypatch, str(tmp_path))
    pty_manager.get_session.return_value = None
    session = _session({WORKSPACE_KEY: "/ws/stale-company"})
    session.conversation_id = "conv-1"

    await CommandExecutor(chat_history_manager=_Chats(COMPANY))._live_pty(session)

    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == str(tmp_path.resolve())
    assert session.metadata[WORKSPACE_KEY] == str(tmp_path.resolve())


@pytest.mark.asyncio
async def test_a_stale_shell_is_not_recreated_when_the_company_no_longer_resolves(monkeypatch, pty_manager):
    _leased(monkeypatch, None)
    pty_manager.get_session.return_value = None
    session = _session({WORKSPACE_KEY: "/ws/company-a"})
    session.conversation_id = "conv-1"

    assert await CommandExecutor(chat_history_manager=_Chats(None))._live_pty(session) is None
    pty_manager.create_session.assert_not_called()
    assert REFUSAL_KEY in session.metadata


def test_an_alive_shell_started_in_another_directory_is_not_reused(pty_manager):
    old = MagicMock(start_cwd="/ws/other-company")
    old.is_alive.return_value = True
    pty_manager.get_session.return_value = old

    SessionManager()._create_or_reuse_pty_session("conv-1", "s-1", "/ws/company-a")

    pty_manager.close_session.assert_called_once_with("conv-1")
    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == "/ws/company-a"


def test_an_alive_shell_started_in_the_workspace_is_reused(pty_manager):
    old = MagicMock(start_cwd="/ws/company-a")
    old.is_alive.return_value = True
    pty_manager.get_session.return_value = old

    assert SessionManager()._create_or_reuse_pty_session("conv-1", "s-1", "/ws/company-a") == "conv-1"
    pty_manager.create_session.assert_not_called()


def test_the_api_view_of_a_session_omits_the_workspace_path_and_refusal_text():
    session = _session({WORKSPACE_KEY: "/ws/company-a", REFUSAL_KEY: "command not run: x", "k": "v"})

    assert session.to_info_dict()["metadata"] == {"k": "v"}


def test_a_shell_with_no_working_directory_is_refused_not_started_in_the_install_root():
    assert simple_pty.SimplePTY("no-cwd", pipefail=True).start(None) is False


@pytest.mark.asyncio
async def test_a_refused_session_tells_the_agent_why_its_command_did_not_run(pty_manager):
    result = await CommandExecutor()._run_typed(
        _session({REFUSAL_KEY: "command not run: the chat belongs to no company, so it has no workspace"}),
        "touch x",
        "touch x",
        1.0,
    )

    assert result["status"] == "error" and "belongs to no company" in result["stderr"]
