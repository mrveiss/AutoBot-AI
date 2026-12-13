# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A command from a chat runs in the chat's leased workspace, never the installation root (#23105)."""

import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agents.overseer.step_executor_agent import StepExecutorAgent
from api.schemas_terminal import SecurityLevel
from api.terminal_handlers import TerminalWebSocket
from constants.path_constants import PATH
from llc.services.workspace_lease import (
    SESSION_RELEASE_REASON,
    WorkspaceCapacityExhausted,
    WorkspaceLeaseHeld,
    session_workspace_path,
)
from security.session_owner_errors import SessionOwnerUnreadable
from services import simple_pty
from services.agent_terminal import session_workspace
from services.agent_terminal.command_executor import CommandExecutor
from services.agent_terminal.models import REFUSAL_KEY, WORKSPACE_KEY, AgentTerminalSession
from services.agent_terminal.session_manager import SessionManager
from services.agent_terminal.session_workspace import WorkspaceUnavailable
from services.command_approval_manager import AgentRole

COMPANY = str(uuid.uuid4())


def _config(root):
    """The SSOT path config with *root* as the workspaces root (``None``: not configured)."""
    path = SimpleNamespace(workspaces_dir=str(root) if root else "", resolve=lambda value: Path(value))
    return SimpleNamespace(path=path)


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


@pytest.fixture
def leasing(monkeypatch, tmp_path):
    """A configured workspaces root and a lease taker that answers with the real session directory."""
    root = tmp_path / "workspaces"
    monkeypatch.setattr(session_workspace, "config", _config(root))
    db = MagicMock()
    db.commit = AsyncMock()

    @asynccontextmanager
    async def _db():
        yield db

    monkeypatch.setattr(session_workspace, "get_async_session_factory", lambda: _db)
    taken = AsyncMock(
        side_effect=lambda _db, company_id, owner, root: SimpleNamespace(
            path=session_workspace_path(root, company_id, owner)
        )
    )
    monkeypatch.setattr(session_workspace, "acquire_session_workspace", taken)
    released = AsyncMock()
    monkeypatch.setattr(session_workspace, "release_for_owner", released)
    return SimpleNamespace(root=root.resolve(), taken=taken, released=released, db=db)


async def _setup(chats, metadata, conversation="conv-1"):
    return await SessionManager(chat_history_manager=chats)._setup_pty_for_session("s-1", conversation, None, metadata)


@pytest.mark.asyncio
async def test_a_company_chat_leases_its_own_workspace_and_its_shell_starts_under_the_configured_root(
    leasing, pty_manager
):
    metadata: dict = {}

    assert await _setup(_Chats(COMPANY), metadata) == "conv-1"

    kwargs = leasing.taken.await_args.kwargs
    assert kwargs["owner"] == "chat:conv-1" and kwargs["company_id"] == uuid.UUID(COMPANY)
    cwd = pty_manager.create_session.call_args.kwargs["initial_cwd"]
    assert cwd == metadata[WORKSPACE_KEY]
    assert cwd.startswith(str(leasing.root / COMPANY)) and not cwd.startswith(str(PATH.PROJECT_ROOT))
    leasing.db.commit.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("company", [None, "", SessionOwnerUnreadable("conv-1")])
async def test_a_chat_with_no_readable_company_gets_no_shell_and_never_the_install_root(leasing, pty_manager, company):
    metadata: dict = {}

    assert await _setup(_Chats(company), metadata) is None
    pty_manager.create_session.assert_not_called()
    leasing.taken.assert_not_awaited()
    assert metadata[REFUSAL_KEY].startswith("command not run: ") and WORKSPACE_KEY not in metadata


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure, reason", [(WorkspaceLeaseHeld("x"), "another holder"), (WorkspaceCapacityExhausted("x"), "slot")]
)
async def test_a_lease_that_cannot_be_taken_is_a_refusal_not_another_runs_workspace(
    leasing, pty_manager, failure, reason
):
    leasing.taken.side_effect = failure
    metadata: dict = {}

    assert await _setup(_Chats(COMPANY), metadata) is None
    assert reason in metadata[REFUSAL_KEY]
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_no_configured_workspaces_root_means_no_shell(leasing, pty_manager, monkeypatch):
    monkeypatch.setattr(session_workspace, "config", _config(None))
    metadata: dict = {}

    assert await _setup(_Chats(COMPANY), metadata) is None
    assert "no workspaces root is configured" in metadata[REFUSAL_KEY]
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("place", [lambda: PATH.PROJECT_ROOT / "ws", lambda: PATH.PROJECT_ROOT.parent])
async def test_a_root_inside_or_above_the_installation_root_is_refused(leasing, pty_manager, monkeypatch, place):
    monkeypatch.setattr(session_workspace, "config", _config(place()))
    metadata: dict = {}

    assert await _setup(_Chats(COMPANY), metadata) is None
    assert "overlaps the installation root" in metadata[REFUSAL_KEY]
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_a_lease_path_that_escapes_the_root_is_refused(leasing, pty_manager, tmp_path):
    leasing.taken.side_effect = None
    leasing.taken.return_value = SimpleNamespace(path=str(tmp_path / "elsewhere"))
    metadata: dict = {}

    assert await _setup(_Chats(COMPANY), metadata) is None
    assert "outside the workspaces root" in metadata[REFUSAL_KEY]


@pytest.mark.asyncio
async def test_a_caller_supplied_workspace_in_metadata_is_never_trusted(leasing, pty_manager):
    manager = SessionManager(chat_history_manager=_Chats(None))
    manager._owner_for = AsyncMock(return_value="alice")
    manager._restore_pending_approval = AsyncMock()

    session = await manager.create_session(
        agent_id="a", agent_role=AgentRole.CHAT_AGENT, conversation_id="conv-1", metadata={WORKSPACE_KEY: "/"}
    )

    assert WORKSPACE_KEY not in session.metadata and session.pty_session_id is None


@pytest.mark.asyncio
async def test_closing_a_session_releases_the_chats_workspace_lease(leasing):
    manager = SessionManager(chat_history_manager=_Chats(COMPANY))
    manager.sessions["s-1"] = _session({}, conversation="conv-1")

    assert await manager.close_session("s-1") is True

    assert leasing.released.await_args.args[1:] == ("chat:conv-1", SESSION_RELEASE_REASON)


def _session(metadata, conversation=None):
    return AgentTerminalSession(
        session_id="s-1",
        agent_id="a",
        agent_role=AgentRole.CHAT_AGENT,
        pty_session_id="conv-1",
        conversation_id=conversation,
        metadata=metadata,
    )


@pytest.mark.asyncio
async def test_a_stale_shell_is_recreated_in_the_workspace_resolved_now(leasing, pty_manager):
    session = _session({WORKSPACE_KEY: "/stale"}, conversation="conv-1")

    await CommandExecutor(chat_history_manager=_Chats(COMPANY))._live_pty(session)

    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == session.metadata[WORKSPACE_KEY]
    assert session.metadata[WORKSPACE_KEY].startswith(str(leasing.root))


@pytest.mark.asyncio
async def test_a_stale_shell_is_not_recreated_when_the_company_no_longer_resolves(leasing, pty_manager):
    session = _session({WORKSPACE_KEY: "/ws/company-a"}, conversation="conv-1")

    assert await CommandExecutor(chat_history_manager=_Chats(None))._live_pty(session) is None
    pty_manager.create_session.assert_not_called()
    assert REFUSAL_KEY in session.metadata


@pytest.mark.asyncio
async def test_an_alive_shell_started_elsewhere_is_replaced_not_used(leasing, pty_manager):
    old = MagicMock(start_cwd=str(PATH.PROJECT_ROOT))
    old.is_alive.return_value = True
    pty_manager.get_session.return_value = old
    session = _session({}, conversation="conv-1")

    await CommandExecutor(chat_history_manager=_Chats(COMPANY))._live_pty(session)

    pty_manager.close_session.assert_called_once_with("conv-1")
    assert not pty_manager.create_session.call_args.kwargs["initial_cwd"].startswith(str(PATH.PROJECT_ROOT))


def test_reuse_of_an_alive_shell_requires_the_same_start_directory(pty_manager):
    old = MagicMock(start_cwd="/ws/other-company")
    old.is_alive.return_value = True
    pty_manager.get_session.return_value = old

    SessionManager()._create_or_reuse_pty_session("conv-1", "s-1", "/ws/company-a")

    pty_manager.close_session.assert_called_once_with("conv-1")
    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == "/ws/company-a"


def test_the_api_view_of_a_session_omits_the_workspace_path_and_refusal_text():
    session = _session({WORKSPACE_KEY: "/ws/company-a", REFUSAL_KEY: "command not run: x", "k": "v"})

    assert session.to_info_dict()["metadata"] == {"k": "v"}


def test_a_shell_with_no_working_directory_is_refused_not_started_in_the_install_root():
    assert simple_pty.SimplePTY("no-cwd", pipefail=True).start(None) is False


@pytest.mark.asyncio
async def test_a_refused_session_tells_the_agent_why_its_command_did_not_run(leasing, pty_manager):
    result = await CommandExecutor(chat_history_manager=_Chats(None))._run_typed(
        _session({}, conversation="conv-1"), "touch x", "touch x", 1.0
    )

    assert result["status"] == "error" and "belongs to no company" in result["stderr"]


@pytest.mark.asyncio
async def test_the_user_terminal_starts_in_the_chats_workspace(leasing, pty_manager):
    terminal = TerminalWebSocket(MagicMock(), "t-1", SecurityLevel.STANDARD, conversation_id="conv-1")
    terminal.chat_history_manager = _Chats(COMPANY)

    await terminal._init_pty_process()

    cwd = pty_manager.create_session.call_args.kwargs["initial_cwd"]
    assert cwd.startswith(str(leasing.root / COMPANY)) and terminal._get_session_cwd() == cwd


@pytest.mark.asyncio
async def test_the_user_terminal_with_no_chat_has_no_shell_and_never_the_install_root(leasing, pty_manager):
    terminal = TerminalWebSocket(MagicMock(), "t-1", SecurityLevel.STANDARD, conversation_id=None)

    await terminal._init_pty_process()

    pty_manager.create_session.assert_not_called()
    assert terminal.pty_process is None and terminal._get_session_cwd() is None


@pytest.mark.asyncio
async def test_the_overseer_starts_in_the_chats_workspace(leasing, pty_manager, monkeypatch):
    monkeypatch.setattr("agents.overseer.step_executor_agent.simple_pty_manager", pty_manager)
    monkeypatch.setattr("agents.overseer.step_executor_agent.PTY_AVAILABLE", True)
    executor = StepExecutorAgent("conv-1", explanation_service=MagicMock(), chat_history_manager=_Chats(COMPANY))

    await executor._live_pty()

    assert pty_manager.create_session.call_args.kwargs["initial_cwd"].startswith(str(leasing.root / COMPANY))


@pytest.mark.asyncio
async def test_the_overseer_with_no_company_runs_nothing_and_never_in_the_install_root(
    leasing, pty_manager, monkeypatch
):
    monkeypatch.setattr("agents.overseer.step_executor_agent.simple_pty_manager", pty_manager)
    monkeypatch.setattr("agents.overseer.step_executor_agent.PTY_AVAILABLE", True)
    executor = StepExecutorAgent("conv-1", explanation_service=MagicMock(), chat_history_manager=_Chats(None))

    with pytest.raises(WorkspaceUnavailable, match="no company"):
        await executor._live_pty()
    pty_manager.create_session.assert_not_called()
