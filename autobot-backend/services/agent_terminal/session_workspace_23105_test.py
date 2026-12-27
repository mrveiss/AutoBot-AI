# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A command from a chat runs in its own leased workspace, never the installation root (#23105)."""

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError, OperationalError

from api import terminal_workspace as terminal_workspace_module
from api.terminal_handlers import session_manager as terminal_manager
from api.terminal_workspace import require_terminal_chat_owner
from autobot_shared.eventually import eventually
from constants.path_constants import PATH
from llc.services.workspace_lease import (
    SESSION_RELEASE_REASON,
    WorkspaceCapacityExhausted,
    WorkspaceHolderReleased,
    WorkspaceLeaseHeld,
)
from security.session_owner_errors import SessionOwnerUnreadable
from services import simple_pty
from services.agent_terminal import session_manager as session_manager_module
from services.agent_terminal import session_workspace
from services.agent_terminal.command_executor import CommandExecutor
from services.agent_terminal.models import REFUSAL_KEY, WORKSPACE_KEY, AgentTerminalSession
from services.agent_terminal.session_manager import SessionManager
from services.agent_terminal.session_workspace import GENERIC_REFUSAL
from services.agent_terminal.workspace_fence import CHAT_NOT_YOURS
from services.command_approval_manager import AgentRole
from testkit.agent_terminal_workspace import ALICE, COMPANY, Chats, config_for
from utils.workspaces_root import overlaps_install_root

#: What the process-local maps of the workspace are keyed on for chat ``conv-1`` of the test company.
CHAT_KEY = (uuid.UUID(COMPANY), "chat:conv-1")


async def _setup(chats, metadata, owner=ALICE, conversation="conv-1", principal_id=None, tenant_id=None):
    return await SessionManager(chat_history_manager=chats)._setup_pty_for_session(
        "s-1", conversation, owner, metadata, principal_id, tenant_id
    )


# --- the agent terminal ------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_company_chat_leases_its_own_workspace_and_its_shell_starts_under_the_configured_root(
    leasing, pty_manager
):
    metadata: dict = {}

    assert await _setup(Chats(COMPANY), metadata) == "conv-1"

    kwargs = leasing.taken.await_args.kwargs
    assert kwargs["owner"] == "chat:conv-1" and kwargs["company_id"] == uuid.UUID(COMPANY)
    cwd = pty_manager.create_session.call_args.kwargs["initial_cwd"]
    assert cwd == metadata[WORKSPACE_KEY]
    assert Path(cwd).is_relative_to(leasing.root / COMPANY) and not Path(cwd).is_relative_to(
        Path(str(PATH.PROJECT_ROOT)).resolve()
    )
    leasing.db.commit.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("company", [None, "", SessionOwnerUnreadable("conv-1")])
async def test_a_chat_with_no_readable_company_gets_no_shell_and_never_the_install_root(leasing, pty_manager, company):
    metadata: dict = {}

    assert await _setup(Chats(company), metadata) is None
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

    assert await _setup(Chats(COMPANY), metadata) is None
    assert metadata[REFUSAL_KEY] == f"command not run: {GENERIC_REFUSAL}"
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_two_first_acquires_racing_retry_and_renew_the_lease_the_other_took(leasing, pty_manager):
    real = leasing.taken.side_effect
    attempts = []

    def raced_once(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise IntegrityError("insert", {}, Exception("uq_llc_workspace_leases_live_path"))
        return real(*args, **kwargs)

    leasing.taken.side_effect = raced_once

    assert await _setup(Chats(COMPANY), {}) == "conv-1"
    assert leasing.taken.await_count == 2


@pytest.mark.asyncio
async def test_a_deployment_matter_is_refused_with_the_generic_text_and_no_config_detail(
    leasing, pty_manager, monkeypatch
):
    metadata: dict = {}
    monkeypatch.setattr(session_workspace, "config", config_for(None))  # no workspaces root configured

    assert await _setup(Chats(COMPANY), metadata) is None
    assert metadata[REFUSAL_KEY] == f"command not run: {GENERIC_REFUSAL}"
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("place", [lambda: PATH.PROJECT_ROOT / "ws", lambda: PATH.PROJECT_ROOT.parent])
async def test_a_root_inside_or_above_the_installation_root_is_refused(leasing, pty_manager, monkeypatch, place):
    monkeypatch.setattr(session_workspace, "config", config_for(place()))
    metadata: dict = {}

    assert await _setup(Chats(COMPANY), metadata) is None
    assert "installation root" not in metadata[REFUSAL_KEY]
    pty_manager.create_session.assert_not_called()
    leasing.taken.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_lease_path_that_escapes_the_root_is_refused(leasing, pty_manager, tmp_path):
    leasing.taken.side_effect = None
    leasing.taken.return_value = SimpleNamespace(path=str(tmp_path / "elsewhere" / "x"))

    assert await _setup(Chats(COMPANY), {}) is None
    assert not (tmp_path / "elsewhere").exists(), "an escaping path is refused before anything is created"


def test_a_sibling_whose_name_extends_the_install_root_is_not_inside_it():
    """``<install>-evil`` is not inside ``<install>``: the overlap check compares paths, never string prefixes."""
    install = Path(str(PATH.PROJECT_ROOT)).resolve()
    sibling = install.parent / f"{install.name}-evil"

    assert not overlaps_install_root(sibling)


def test_a_path_in_a_sibling_whose_name_extends_the_root_is_refused(tmp_path, monkeypatch):
    """``<root>-evil/x`` is outside ``<root>``: containment is by path, never by string prefix."""
    monkeypatch.setattr(session_workspace, "overlaps_install_root", lambda resolved: False)  # only the root check
    with pytest.raises(session_workspace.WorkspaceUnavailable):
        session_workspace._contained(tmp_path / "ws-evil" / "x", (tmp_path / "ws").resolve())


@pytest.mark.asyncio
async def test_a_company_directory_that_is_a_symlink_out_of_the_root_is_refused_before_anything_is_made(
    leasing, pty_manager, tmp_path
):
    outside = tmp_path / "outside"
    outside.mkdir()
    leasing.root.mkdir(parents=True)
    (leasing.root / COMPANY).symlink_to(outside)

    assert await _setup(Chats(COMPANY), {}) is None
    assert list(outside.iterdir()) == [], "nothing was created through the symlink"


@pytest.mark.asyncio
async def test_the_company_and_session_directories_are_private(leasing, pty_manager):
    metadata: dict = {}
    await _setup(Chats(COMPANY), metadata)

    for directory in (Path(metadata[WORKSPACE_KEY]), Path(metadata[WORKSPACE_KEY]).parent):
        assert directory.stat().st_mode & 0o777 == 0o700


# --- who may take a chat's workspace -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_non_owner_gets_no_workspace_and_no_renewal(leasing, pty_manager):
    metadata: dict = {}

    assert await _setup(Chats(COMPANY, owner="bob"), metadata, owner=ALICE) is None
    leasing.taken.assert_not_awaited()
    pty_manager.create_session.assert_not_called()
    assert metadata[REFUSAL_KEY] == f"command not run: {CHAT_NOT_YOURS}"


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [None, ""])
async def test_a_caller_with_no_authenticated_name_gets_no_workspace(leasing, pty_manager, caller):
    assert await _setup(Chats(COMPANY), {}, owner=caller) is None
    leasing.taken.assert_not_awaited()


@pytest.mark.asyncio
async def test_creating_a_terminal_session_for_another_users_chat_is_a_403(monkeypatch):
    monkeypatch.setattr(terminal_workspace_module, "get_chat_history_manager", lambda request: Chats(COMPANY, "bob"))

    with pytest.raises(HTTPException) as refused:
        await require_terminal_chat_owner(MagicMock(), "conv-1", ALICE)

    assert refused.value.status_code == 403 and refused.value.detail == terminal_workspace_module.CHAT_NOT_YOURS
    await require_terminal_chat_owner(MagicMock(), None, ALICE)  # no chat named: nothing to verify here


@pytest.mark.asyncio
async def test_a_caller_supplied_workspace_in_metadata_is_never_trusted(leasing, pty_manager):
    manager = SessionManager(chat_history_manager=Chats(None))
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
async def test_closing_a_session_releases_its_holder_of_the_chats_workspace(leasing):
    manager = SessionManager(chat_history_manager=Chats(COMPANY))
    manager.sessions["s-1"] = _agent_session()

    assert await manager.close_session("s-1") is True

    assert leasing.released.await_args.args[1:] == ("chat:conv-1", "agent:s-1", SESSION_RELEASE_REASON)


@pytest.mark.asyncio
async def test_a_failed_shell_start_lets_go_of_the_workspace_it_took(leasing, pty_manager):
    pty_manager.create_session.return_value = None

    assert await _setup(Chats(COMPANY), {}) is None

    assert leasing.released.await_args.args[1:3] == ("chat:conv-1", "agent:s-1")


@pytest.mark.asyncio
async def test_a_live_shell_keeps_its_lease_alive_between_commands_and_the_beat_stops_with_the_last_holder(
    leasing, pty_manager, monkeypatch
):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    taken_at_start = leasing.taken.await_count

    await eventually(lambda: leasing.taken.await_count > taken_at_start)

    assert leasing.taken.await_count > taken_at_start, "the lease is renewed with no command running"
    beat = session_workspace._heartbeats[CHAT_KEY]
    await session_workspace.release_workspace_hold("chat:conv-1", "agent:s-1")
    await asyncio.sleep(0)
    assert beat.cancelled() or beat.done()
    assert CHAT_KEY not in session_workspace._heartbeats


@pytest.mark.asyncio
async def test_a_database_error_in_one_beat_does_not_end_the_heartbeat(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    real_take = session_workspace._take_lease
    calls = {"n": 0}

    async def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("SELECT", {}, Exception("connection lost"))
        return await real_take(*args, **kwargs)

    monkeypatch.setattr(session_workspace, "_take_lease", flaky)
    await eventually(lambda: calls["n"] >= 2)

    assert calls["n"] >= 2, "the beat after the failed one still renews"
    assert not session_workspace._heartbeats[CHAT_KEY].done()


@pytest.mark.asyncio
async def test_a_database_error_releasing_a_ghost_holder_does_not_end_the_heartbeat(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    calls = {"n": 0}
    real_take = session_workspace._take_lease

    async def drops_a_holder(*args, **kwargs):
        calls["n"] += 1
        holders = session_workspace._holders[CHAT_KEY]
        holders.discard(args[3])  # released mid-beat ...
        holders.add(f"shell:{calls['n']}")  # ... while another shell keeps the workspace in use
        return await real_take(*args, **kwargs)

    async def failing_release(key, holder):
        raise OperationalError("UPDATE", {}, Exception("connection lost"))

    monkeypatch.setattr(session_workspace, "_take_lease", drops_a_holder)
    monkeypatch.setattr(session_workspace, "_release_in_db", failing_release)
    await eventually(lambda: calls["n"] >= 2)

    assert calls["n"] >= 2, "the beat after the failed ghost release still runs"
    assert not session_workspace._heartbeats[CHAT_KEY].done()


@pytest.mark.asyncio
async def test_a_finished_heartbeat_is_restarted_by_the_next_shell(leasing):
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    dead = session_workspace._heartbeats[CHAT_KEY]
    dead.cancel()
    await asyncio.gather(dead, return_exceptions=True)

    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "shell:s-2")

    assert session_workspace._heartbeats[CHAT_KEY] is not dead


@pytest.mark.asyncio
async def test_a_lease_released_mid_beat_does_not_keep_a_ghost_holder(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    real_take = session_workspace._take_lease

    async def released_meanwhile(*args, **kwargs):
        session_workspace._holders[CHAT_KEY].discard("agent:s-1")
        return await real_take(*args, **kwargs)

    monkeypatch.setattr(session_workspace, "_take_lease", released_meanwhile)
    await eventually(lambda: leasing.released.await_args is not None)

    assert leasing.released.await_args.args[1:3] == ("chat:conv-1", "agent:s-1")


@pytest.mark.asyncio
async def test_a_session_another_worker_closes_is_released_from_its_store_record(leasing, monkeypatch):
    monkeypatch.setattr(session_manager_module, "usable_redis", lambda client: True)
    manager = SessionManager(chat_history_manager=Chats(COMPANY), redis_client=object())
    monkeypatch.setattr(session_manager_module, "read_record", AsyncMock(return_value={"conversation_id": "conv-1"}))
    manager._close_in_store = AsyncMock(return_value=True)

    assert await manager.close_session("s-1") is True

    assert leasing.released.await_args.args[1] == "chat:conv-1"


@pytest.mark.asyncio
async def test_a_database_error_on_release_neither_fails_nor_skips_the_close(leasing):
    leasing.released.side_effect = RuntimeError("database is down")
    manager = SessionManager(chat_history_manager=Chats(COMPANY))
    manager.sessions["s-1"] = _agent_session()

    assert await manager.close_session("s-1") is True
    assert "s-1" not in manager.sessions
    assert await manager.close_session("s-1") is False, "closing again is a no-op, not an error"


# --- recreate and reuse ------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_stale_shell_is_recreated_in_the_workspace_resolved_now(leasing, pty_manager):
    session = _agent_session(metadata={WORKSPACE_KEY: "/stale"})

    await CommandExecutor(chat_history_manager=Chats(COMPANY))._live_pty(session)

    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == session.metadata[WORKSPACE_KEY]
    assert Path(session.metadata[WORKSPACE_KEY]).is_relative_to(leasing.root)


@pytest.mark.asyncio
async def test_a_stale_shell_is_not_recreated_when_the_company_no_longer_resolves(leasing, pty_manager):
    session = _agent_session(metadata={WORKSPACE_KEY: "/ws/company-a"})

    assert await CommandExecutor(chat_history_manager=Chats(None))._live_pty(session) is None
    pty_manager.create_session.assert_not_called()
    assert REFUSAL_KEY in session.metadata


@pytest.mark.asyncio
async def test_a_shell_is_not_recreated_for_a_user_who_does_not_own_the_chat(leasing, pty_manager):
    session = _agent_session()
    session.owner = "mallory"

    assert await CommandExecutor(chat_history_manager=Chats(COMPANY))._live_pty(session) is None
    leasing.taken.assert_not_awaited()
    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_an_alive_shell_started_elsewhere_is_replaced_not_used(leasing, pty_manager):
    old = MagicMock(start_cwd=str(PATH.PROJECT_ROOT))
    old.is_alive.return_value = True
    pty_manager.get_session.return_value = old

    await CommandExecutor(chat_history_manager=Chats(COMPANY))._live_pty(_agent_session())

    pty_manager.close_session.assert_called_once_with("conv-1")
    assert not Path(pty_manager.create_session.call_args.kwargs["initial_cwd"]).is_relative_to(
        Path(str(PATH.PROJECT_ROOT)).resolve()
    )


def test_reuse_of_an_alive_shell_requires_the_same_start_directory(pty_manager):
    old = MagicMock(start_cwd="/ws/other-company")
    old.is_alive.return_value = True
    pty_manager.get_session.return_value = old

    SessionManager()._create_or_reuse_pty_session("conv-1", "s-1", "/ws/company-a")

    pty_manager.close_session.assert_called_once_with("conv-1")
    assert pty_manager.create_session.call_args.kwargs["initial_cwd"] == "/ws/company-a"


@pytest.mark.asyncio
async def test_a_refused_session_tells_the_agent_why_its_command_did_not_run(leasing, pty_manager):
    result = await CommandExecutor(chat_history_manager=Chats(None))._run_typed(
        _agent_session(), "touch x", "touch x", 1.0
    )

    assert result["status"] == "error" and "belongs to no company" in result["stderr"]


def test_the_api_view_of_a_session_omits_the_workspace_path_and_refusal_text():
    session = _agent_session(metadata={WORKSPACE_KEY: "/ws/company-a", REFUSAL_KEY: "command not run: x", "k": "v"})

    assert session.to_info_dict()["metadata"] == {"k": "v"}


def test_a_shell_with_no_working_directory_is_refused_not_started_in_the_install_root():
    assert simple_pty.SimplePTY("no-cwd", pipefail=True).start(None) is False


@pytest.mark.asyncio
async def test_an_agent_terminal_with_no_chat_uses_the_owning_users_workspace(leasing, pty_manager):
    metadata: dict = {}

    assert await _setup(None, metadata, conversation=None, principal_id="p-alice", tenant_id=COMPANY) == "s-1"

    assert leasing.taken.await_args.kwargs["owner"] == "user:p-alice"
    assert Path(metadata[WORKSPACE_KEY]).is_relative_to(leasing.root)


@pytest.mark.asyncio
async def test_an_agent_terminal_with_no_chat_and_no_authenticated_user_runs_nothing(leasing, pty_manager):
    metadata: dict = {}

    assert await _setup(None, metadata, conversation=None) is None
    leasing.taken.assert_not_awaited()
    assert REFUSAL_KEY in metadata


@pytest.mark.asyncio
async def test_a_hold_closed_on_another_worker_is_dropped_by_the_beat_not_renewed_again(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    beat = session_workspace._heartbeats[CHAT_KEY]
    leasing.taken.side_effect = WorkspaceHolderReleased("closed elsewhere")

    await asyncio.wait_for(beat, 5)  # the beat ends with its last holder

    assert CHAT_KEY not in session_workspace._holders
    assert CHAT_KEY not in session_workspace._heartbeats
    assert leasing.taken.await_args.kwargs["renew_only"] is True, "a beat renews, it never re-takes the hold"


@pytest.mark.asyncio
async def test_a_directory_that_cannot_be_prepared_lets_go_of_the_hold_it_just_took(leasing, monkeypatch):
    monkeypatch.setattr(
        session_workspace, "_session_directory", MagicMock(side_effect=session_workspace._unavailable("x"))
    )

    with pytest.raises(session_workspace.WorkspaceUnavailable):
        await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")

    assert leasing.released.await_args.args[1:3] == ("chat:conv-1", "agent:s-1")


@pytest.mark.asyncio
async def test_a_directory_that_cannot_be_prepared_keeps_a_hold_that_was_already_live(leasing, monkeypatch):
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    monkeypatch.setattr(
        session_workspace, "_session_directory", MagicMock(side_effect=session_workspace._unavailable("x"))
    )

    with pytest.raises(session_workspace.WorkspaceUnavailable):
        await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")

    leasing.released.assert_not_awaited()
    assert "agent:s-1" in session_workspace._holders[CHAT_KEY]


@pytest.mark.asyncio
async def test_a_failed_database_release_is_retried_until_it_lands(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    attempts = []

    async def down_once(*args, **kwargs):
        attempts.append(args[1:3])
        if len(attempts) == 1:
            raise RuntimeError("database is down")

    leasing.released.side_effect = down_once

    await session_workspace.release_workspace_hold("chat:conv-1", "agent:s-1")
    assert session_workspace._pending_release == {CHAT_KEY: {"agent:s-1"}}
    await asyncio.wait_for(session_workspace._retries[CHAT_KEY], 5)  # the retry ends when the release lands

    assert attempts == [("chat:conv-1", "agent:s-1")] * 2
    assert CHAT_KEY not in session_workspace._pending_release


@pytest.mark.asyncio
async def test_a_holder_taken_again_while_its_release_is_pending_is_not_released_from_under_its_shell(
    leasing, monkeypatch
):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.2)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    leasing.released.side_effect = [RuntimeError("database is down")]
    await session_workspace.release_workspace_hold("chat:conv-1", "agent:s-1")

    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    await asyncio.wait_for(session_workspace._retries[CHAT_KEY], 5)

    assert leasing.released.await_count == 1, "the retry saw the holder active and let it be"
    assert "agent:s-1" in session_workspace._holders[CHAT_KEY]


@pytest.mark.asyncio
async def test_shutdown_cancels_every_heartbeat_and_retry(leasing):
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    beat = session_workspace._heartbeats[CHAT_KEY]

    await session_workspace.cancel_background_tasks()

    assert beat.cancelled() and not session_workspace._heartbeats and not session_workspace._retries


@pytest.mark.asyncio
async def test_a_superseded_heartbeat_ends_instead_of_beating_untracked(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")
    old = session_workspace._heartbeats[CHAT_KEY]
    session_workspace._heartbeats[CHAT_KEY] = asyncio.create_task(asyncio.sleep(3600))  # the tracked one

    await asyncio.wait_for(old, 5)

    assert old.done() and not old.cancelled()
    session_workspace._heartbeats[CHAT_KEY].cancel()


@pytest.mark.asyncio
async def test_a_session_set_up_with_no_shell_starts_one_when_a_later_command_can_resolve_its_workspace(
    leasing, pty_manager
):
    session = _agent_session()
    session.pty_session_id = None  # setup found no PTY capacity

    pty = await CommandExecutor(chat_history_manager=Chats(COMPANY))._live_pty(session)

    assert pty is not None and session.pty_session_id == "conv-1"
    assert pty_manager.create_session.call_args.args[0] == "conv-1"


@pytest.mark.asyncio
async def test_a_shell_a_later_command_starts_is_registered_with_its_owner_and_chat(leasing, pty_manager, monkeypatch):
    configs: dict = {}
    monkeypatch.setattr(terminal_manager, "session_configs", configs)
    session = _agent_session()
    session.pty_session_id = None  # setup found no PTY capacity

    await CommandExecutor(chat_history_manager=Chats(COMPANY))._live_pty(session)

    assert configs["conv-1"]["owner"] == ALICE and configs["conv-1"]["conversation_id"] == "conv-1"
