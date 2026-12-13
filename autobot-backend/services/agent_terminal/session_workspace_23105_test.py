# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A command from a chat or terminal runs in its own leased workspace, never the installation root (#23105)."""

import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from agents.overseer import step_executor_agent as overseer_module
from agents.overseer.step_executor_agent import StepExecutorAgent
from api import terminal_handlers
from api import terminal_workspace as terminal_workspace_module
from api.schemas_terminal import SecurityLevel
from api.terminal_handlers import TerminalWebSocket
from api.terminal_workspace import require_terminal_chat_owner
from constants.path_constants import PATH
from llc.services.workspace_lease import (
    SESSION_RELEASE_REASON,
    WorkspaceCapacityExhausted,
    WorkspaceLeaseHeld,
    session_workspace_path,
)
from security.session_owner_errors import SessionOwnerUnreadable
from services import simple_pty
from services.agent_terminal import session_manager as session_manager_module
from services.agent_terminal import session_workspace
from services.agent_terminal.command_executor import CommandExecutor
from services.agent_terminal.models import REFUSAL_KEY, WORKSPACE_KEY, AgentTerminalSession
from services.agent_terminal.session_manager import SessionManager
from services.agent_terminal.session_workspace import GENERIC_REFUSAL
from services.command_approval_manager import AgentRole

COMPANY = str(uuid.uuid4())
ALICE = "alice"


def _config(root):
    """The SSOT path config with *root* as the workspaces root (``None``: not configured)."""
    path = SimpleNamespace(workspaces_dir=str(root) if root else "", resolve=lambda value: Path(value))
    return SimpleNamespace(path=path)


class _Chats:
    """The chat history reads the workspace needs: the chat's company and its owner."""

    def __init__(self, company, owner=ALICE):
        self._company, self._owner = company, owner

    async def get_session_company(self, session_id):
        if isinstance(self._company, Exception):
            raise self._company
        return self._company

    async def get_session_owner(self, session_id):
        return self._owner


@pytest.fixture(autouse=True)
def _no_holders():
    session_workspace._holders.clear()
    yield
    session_workspace._holders.clear()


@pytest.fixture
def pty_manager(monkeypatch):
    """The PTY manager, recording the cwd each shell is started in."""
    manager = MagicMock()
    manager.get_session.return_value = None
    manager.create_session.return_value = MagicMock()
    for module in (session_workspace, terminal_handlers):
        monkeypatch.setattr(module, "simple_pty_manager", manager)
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


async def _setup(chats, metadata, owner=ALICE, conversation="conv-1"):
    return await SessionManager(chat_history_manager=chats)._setup_pty_for_session("s-1", conversation, owner, metadata)


# --- the agent terminal ------------------------------------------------------------------------------------------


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
@pytest.mark.parametrize("failure", [WorkspaceLeaseHeld("x"), WorkspaceCapacityExhausted("x")])
async def test_a_lease_that_cannot_be_taken_is_a_generic_refusal_not_another_runs_workspace(
    leasing, pty_manager, failure
):
    leasing.taken.side_effect = failure
    metadata: dict = {}

    assert await _setup(_Chats(COMPANY), metadata) is None
    assert metadata[REFUSAL_KEY] == f"command not run: {GENERIC_REFUSAL}"
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_two_first_acquires_racing_retry_and_renew_the_lease_the_other_took(leasing, pty_manager):
    real = leasing.taken.side_effect
    leasing.taken.side_effect = [IntegrityError("insert", {}, Exception("uq_llc_workspace_leases_live_path")), real]

    assert await _setup(_Chats(COMPANY), {}) == "conv-1"
    assert leasing.taken.await_count == 2


@pytest.mark.asyncio
async def test_a_deployment_matter_is_refused_with_the_generic_text_and_no_config_detail(
    leasing, pty_manager, monkeypatch
):
    metadata: dict = {}
    monkeypatch.setattr(session_workspace, "config", _config(None))  # no workspaces root configured

    assert await _setup(_Chats(COMPANY), metadata) is None
    assert metadata[REFUSAL_KEY] == f"command not run: {GENERIC_REFUSAL}"
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("place", [lambda: PATH.PROJECT_ROOT / "ws", lambda: PATH.PROJECT_ROOT.parent])
async def test_a_root_inside_or_above_the_installation_root_is_refused(leasing, pty_manager, monkeypatch, place):
    monkeypatch.setattr(session_workspace, "config", _config(place()))
    metadata: dict = {}

    assert await _setup(_Chats(COMPANY), metadata) is None
    assert "installation root" not in metadata[REFUSAL_KEY]
    pty_manager.create_session.assert_not_called()
    leasing.taken.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_lease_path_that_escapes_the_root_is_refused(leasing, pty_manager, tmp_path):
    leasing.taken.side_effect = None
    leasing.taken.return_value = SimpleNamespace(path=str(tmp_path / "elsewhere" / "x"))

    assert await _setup(_Chats(COMPANY), {}) is None
    assert not (tmp_path / "elsewhere").exists(), "an escaping path is refused before anything is created"


@pytest.mark.asyncio
async def test_a_company_directory_that_is_a_symlink_out_of_the_root_is_refused_before_anything_is_made(
    leasing, pty_manager, tmp_path
):
    outside = tmp_path / "outside"
    outside.mkdir()
    leasing.root.mkdir(parents=True)
    (leasing.root / COMPANY).symlink_to(outside)

    assert await _setup(_Chats(COMPANY), {}) is None
    assert list(outside.iterdir()) == [], "nothing was created through the symlink"


@pytest.mark.asyncio
async def test_the_company_and_session_directories_are_private(leasing, pty_manager):
    metadata: dict = {}
    await _setup(_Chats(COMPANY), metadata)

    for directory in (Path(metadata[WORKSPACE_KEY]), Path(metadata[WORKSPACE_KEY]).parent):
        assert directory.stat().st_mode & 0o777 == 0o700


# --- who may take a chat's workspace -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_non_owner_gets_no_workspace_and_no_renewal(leasing, pty_manager):
    metadata: dict = {}

    assert await _setup(_Chats(COMPANY, owner="bob"), metadata, owner=ALICE) is None
    leasing.taken.assert_not_awaited()
    pty_manager.create_session.assert_not_called()
    assert "yours" in metadata[REFUSAL_KEY]


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [None, ""])
async def test_a_caller_with_no_authenticated_name_gets_no_workspace(leasing, pty_manager, caller):
    assert await _setup(_Chats(COMPANY), {}, owner=caller) is None
    leasing.taken.assert_not_awaited()


@pytest.mark.asyncio
async def test_creating_a_terminal_session_for_another_users_chat_is_a_403(monkeypatch):
    monkeypatch.setattr(terminal_workspace_module, "get_chat_history_manager", lambda request: _Chats(COMPANY, "bob"))

    with pytest.raises(HTTPException) as refused:
        await require_terminal_chat_owner(MagicMock(), "conv-1", ALICE)

    assert refused.value.status_code == 403
    await require_terminal_chat_owner(MagicMock(), None, ALICE)  # no chat named: nothing to verify here


@pytest.mark.asyncio
async def test_a_caller_supplied_workspace_in_metadata_is_never_trusted(leasing, pty_manager):
    manager = SessionManager(chat_history_manager=_Chats(None))
    manager._owner_for = AsyncMock(return_value=ALICE)
    manager._restore_pending_approval = AsyncMock()

    session = await manager.create_session(
        agent_id="a", agent_role=AgentRole.CHAT_AGENT, conversation_id="conv-1", metadata={WORKSPACE_KEY: "/"}
    )

    assert WORKSPACE_KEY not in session.metadata and session.pty_session_id is None


# --- release -----------------------------------------------------------------------------------------------------


def _agent_session(conversation="conv-1", metadata=None):
    return AgentTerminalSession(
        session_id="s-1",
        agent_id="a",
        agent_role=AgentRole.CHAT_AGENT,
        pty_session_id="conv-1",
        conversation_id=conversation,
        owner=ALICE,
        metadata=metadata or {},
    )


@pytest.mark.asyncio
async def test_closing_a_session_releases_the_chats_workspace_lease(leasing):
    manager = SessionManager(chat_history_manager=_Chats(COMPANY))
    manager.sessions["s-1"] = _agent_session()
    session_workspace._holders["chat:conv-1"] = {"agent:s-1"}

    assert await manager.close_session("s-1") is True

    assert leasing.released.await_args.args[1:] == ("chat:conv-1", SESSION_RELEASE_REASON)


@pytest.mark.asyncio
async def test_the_lease_is_kept_until_the_last_user_of_the_workspace_closes(leasing):
    session_workspace._holders["chat:conv-1"] = {"agent:s-1", "terminal:t-1", "overseer:conv-1"}

    await session_workspace.release_workspace("chat:conv-1", "agent:s-1")
    await session_workspace.release_workspace("chat:conv-1", "overseer:conv-1")
    leasing.released.assert_not_awaited()
    await session_workspace.release_workspace("chat:conv-1", "terminal:t-1")

    leasing.released.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_session_another_worker_closes_is_released_from_its_store_record(leasing, monkeypatch):
    manager = SessionManager(chat_history_manager=_Chats(COMPANY), redis_client=object())
    monkeypatch.setattr(session_manager_module, "usable_redis", lambda client: True)
    monkeypatch.setattr(session_manager_module, "read_record", AsyncMock(return_value={"conversation_id": "conv-1"}))
    manager._close_in_store = AsyncMock(return_value=True)

    assert await manager.close_session("s-1") is True

    assert leasing.released.await_args.args[1] == "chat:conv-1"


@pytest.mark.asyncio
async def test_a_database_error_on_release_neither_fails_nor_skips_the_close(leasing):
    leasing.released.side_effect = RuntimeError("database is down")
    manager = SessionManager(chat_history_manager=_Chats(COMPANY))
    manager.sessions["s-1"] = _agent_session()

    assert await manager.close_session("s-1") is True
    assert "s-1" not in manager.sessions
    assert await manager.close_session("s-1") is False, "closing again is a no-op, not an error"


# --- recreate and reuse ------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_stale_shell_is_recreated_in_the_workspace_resolved_now(leasing, pty_manager):
    session = _agent_session(metadata={WORKSPACE_KEY: "/stale"})

    await CommandExecutor(chat_history_manager=_Chats(COMPANY))._live_pty(session)

    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == session.metadata[WORKSPACE_KEY]
    assert session.metadata[WORKSPACE_KEY].startswith(str(leasing.root))


@pytest.mark.asyncio
async def test_a_stale_shell_is_not_recreated_when_the_company_no_longer_resolves(leasing, pty_manager):
    session = _agent_session(metadata={WORKSPACE_KEY: "/ws/company-a"})

    assert await CommandExecutor(chat_history_manager=_Chats(None))._live_pty(session) is None
    pty_manager.create_session.assert_not_called()
    assert REFUSAL_KEY in session.metadata


@pytest.mark.asyncio
async def test_a_shell_is_not_recreated_for_a_user_who_does_not_own_the_chat(leasing, pty_manager):
    session = _agent_session()
    session.owner = "mallory"

    assert await CommandExecutor(chat_history_manager=_Chats(COMPANY))._live_pty(session) is None
    leasing.taken.assert_not_awaited()
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_an_alive_shell_started_elsewhere_is_replaced_not_used(leasing, pty_manager):
    old = MagicMock(start_cwd=str(PATH.PROJECT_ROOT))
    old.is_alive.return_value = True
    pty_manager.get_session.return_value = old

    await CommandExecutor(chat_history_manager=_Chats(COMPANY))._live_pty(_agent_session())

    pty_manager.close_session.assert_called_once_with("conv-1")
    assert not pty_manager.create_session.call_args.kwargs["initial_cwd"].startswith(str(PATH.PROJECT_ROOT))


def test_reuse_of_an_alive_shell_requires_the_same_start_directory(pty_manager):
    old = MagicMock(start_cwd="/ws/other-company")
    old.is_alive.return_value = True
    pty_manager.get_session.return_value = old

    SessionManager()._create_or_reuse_pty_session("conv-1", "s-1", "/ws/company-a")

    pty_manager.close_session.assert_called_once_with("conv-1")
    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == "/ws/company-a"


@pytest.mark.asyncio
async def test_a_refused_session_tells_the_agent_why_its_command_did_not_run(leasing, pty_manager):
    result = await CommandExecutor(chat_history_manager=_Chats(None))._run_typed(
        _agent_session(), "touch x", "touch x", 1.0
    )

    assert result["status"] == "error" and "belongs to no company" in result["stderr"]


def test_the_api_view_of_a_session_omits_the_workspace_path_and_refusal_text():
    session = _agent_session(metadata={WORKSPACE_KEY: "/ws/company-a", REFUSAL_KEY: "command not run: x", "k": "v"})

    assert session.to_info_dict()["metadata"] == {"k": "v"}


def test_a_shell_with_no_working_directory_is_refused_not_started_in_the_install_root():
    assert simple_pty.SimplePTY("no-cwd", pipefail=True).start(None) is False


# --- the user terminal -------------------------------------------------------------------------------------------


def _terminal(chats=None, conversation_id=None, owner=ALICE, org_id=COMPANY):
    terminal = TerminalWebSocket(
        MagicMock(), "t-1", SecurityLevel.STANDARD, conversation_id=conversation_id, owner=owner, org_id=org_id
    )
    terminal.chat_history_manager = chats
    terminal.send_message = AsyncMock()
    return terminal


@pytest.mark.asyncio
async def test_the_user_terminal_of_a_chat_starts_in_the_chats_workspace(leasing, pty_manager):
    terminal = _terminal(_Chats(COMPANY), conversation_id="conv-1")

    await terminal._init_pty_process()

    cwd = pty_manager.create_session.call_args.kwargs["initial_cwd"]
    assert cwd.startswith(str(leasing.root / COMPANY)) and terminal._get_session_cwd() == cwd
    assert leasing.taken.await_args.kwargs["owner"] == "chat:conv-1"


@pytest.mark.asyncio
async def test_a_user_terminal_for_a_chat_the_user_does_not_own_has_no_shell(leasing, pty_manager):
    terminal = _terminal(_Chats(COMPANY, owner="bob"), conversation_id="conv-1")

    await terminal._init_pty_process()

    pty_manager.create_session.assert_not_called()
    leasing.taken.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_tools_terminal_with_no_chat_leases_the_authenticated_users_own_workspace(leasing, pty_manager):
    terminal = _terminal(None, conversation_id=None)

    await terminal._init_pty_process()

    kwargs = leasing.taken.await_args.kwargs
    assert kwargs["owner"] == "user:alice" and kwargs["company_id"] == uuid.UUID(COMPANY)
    cwd = pty_manager.create_session.call_args.kwargs["initial_cwd"]
    assert cwd.startswith(str(leasing.root)) and not cwd.startswith(str(PATH.PROJECT_ROOT))


@pytest.mark.asyncio
@pytest.mark.parametrize("owner, org_id", [(None, COMPANY), (ALICE, None), (ALICE, "not-a-uuid")])
async def test_a_terminal_without_an_authenticated_user_and_organization_has_no_shell(
    leasing, pty_manager, owner, org_id
):
    terminal = _terminal(None, owner=owner, org_id=org_id)

    await terminal._init_pty_process()

    pty_manager.create_session.assert_not_called()
    assert terminal.pty_process is None and terminal._get_session_cwd() is None


@pytest.mark.asyncio
async def test_a_completion_names_only_the_sessions_workspace_never_a_client_directory(leasing, pty_manager):
    terminal = _terminal(_Chats(COMPANY), conversation_id="conv-1")
    await terminal._init_pty_process()
    terminal._completion_service.get_completions = AsyncMock(
        return_value=MagicMock(completions=[], prefix="", common_prefix="")
    )

    await terminal._handle_tab_completion({"text": "ls ", "cursor": 3, "cwd": "/etc"})

    assert terminal._completion_service.get_completions.await_args.args[2] == terminal.workspace_dir


@pytest.mark.asyncio
async def test_a_completion_with_no_workspace_completes_nothing(leasing, pty_manager):
    terminal = _terminal(None, owner=None)
    terminal._completion_service.get_completions = AsyncMock()

    await terminal._handle_tab_completion({"text": "ls ", "cursor": 3, "cwd": "/etc"})

    terminal._completion_service.get_completions.assert_not_awaited()


@pytest.mark.asyncio
async def test_input_renews_the_workspace_lease_and_a_lost_chat_refuses_it(leasing, pty_manager):
    terminal = _terminal(_Chats(COMPANY), conversation_id="conv-1")
    terminal._last_renewal = -1e9

    assert await terminal._renew_workspace() is True
    assert leasing.taken.await_count == 1
    assert await terminal._renew_workspace() is True and leasing.taken.await_count == 1, "throttled"

    terminal.chat_history_manager = _Chats(COMPANY, owner="bob")
    terminal._last_renewal = -1e9
    assert await terminal._renew_workspace() is False
    terminal.send_message.assert_awaited()


@pytest.mark.asyncio
async def test_cleaning_up_a_terminal_releases_the_workspace_once_it_is_the_last_user(leasing, pty_manager):
    terminal = _terminal(_Chats(COMPANY), conversation_id="conv-1")
    await terminal._init_pty_process()

    await terminal._release_workspace()

    assert leasing.released.await_args.args[1] == "chat:conv-1"


# --- the overseer ------------------------------------------------------------------------------------------------


def _overseer(chats, caller=ALICE):
    return StepExecutorAgent("conv-1", explanation_service=MagicMock(), chat_history_manager=chats, caller=caller)


@pytest.mark.asyncio
async def test_the_overseer_without_a_pty_runs_its_subprocess_in_the_workspace_never_the_process_cwd(
    leasing, pty_manager, monkeypatch
):
    monkeypatch.setattr(overseer_module, "PTY_AVAILABLE", False)
    seen = {}

    async def _stream(command, cwd=None, **kwargs):
        seen["cwd"] = cwd
        return
        yield  # pragma: no cover -- an empty async generator

    monkeypatch.setattr(overseer_module, "execute_shell_command_streaming", _stream)
    executor = _overseer(_Chats(COMPANY))

    [chunk async for chunk in executor._execute_command_streaming("touch x")]

    assert seen["cwd"] and seen["cwd"].startswith(str(leasing.root / COMPANY))


@pytest.mark.asyncio
@pytest.mark.parametrize("chats, caller", [(_Chats(None), ALICE), (_Chats(COMPANY, "bob"), ALICE)])
async def test_the_overseer_refuses_without_a_company_or_ownership_and_runs_nothing(
    leasing, pty_manager, monkeypatch, chats, caller
):
    monkeypatch.setattr(overseer_module, "PTY_AVAILABLE", False)
    ran = MagicMock()
    monkeypatch.setattr(overseer_module, "execute_shell_command_streaming", ran)

    chunks = [chunk async for chunk in _overseer(chats, caller)._execute_command_streaming("touch x")]

    assert chunks[-1].chunk_type == "error" and chunks[-1].content.startswith("command not run: ")
    ran.assert_not_called()
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_the_overseer_starts_its_shell_in_the_chats_workspace(leasing, pty_manager, monkeypatch):
    monkeypatch.setattr(overseer_module, "simple_pty_manager", pty_manager)
    monkeypatch.setattr(overseer_module, "PTY_AVAILABLE", True)
    executor = _overseer(_Chats(COMPANY))
    workspace = await session_workspace.conversation_workspace(_Chats(COMPANY), "conv-1", ALICE, "x")

    executor._live_pty(workspace)

    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == workspace
