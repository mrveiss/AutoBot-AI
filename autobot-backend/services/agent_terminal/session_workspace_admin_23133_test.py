# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A platform admin with no organisation gets a workspace keyed on their user id, never a refusal (#23133)."""

import asyncio
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.schemas_terminal import SecurityLevel
from api.terminal_handlers import TerminalWebSocket
from autobot_shared.eventually import eventually
from llc.services.workspace_lease import SESSION_RELEASE_REASON
from services.agent_terminal import session_workspace
from services.agent_terminal.models import REFUSAL_KEY, WORKSPACE_KEY
from services.agent_terminal.session_workspace import ADMIN_WORKSPACE_COMPANY, WorkspaceUnavailable
from testkit.agent_terminal_workspace import ALICE, COMPANY, Chats, drain_event_loop
from utils.workspaces_root import session_workspace_path

ADMIN_ID = str(uuid.uuid4())


def _users(leasing, is_admin):
    """The user table as the authenticated principal's row reads: the statement asked is recorded."""
    answer = MagicMock()
    answer.scalar_one_or_none.return_value = is_admin
    leasing.db.execute = AsyncMock(return_value=answer)


def _asked_user_id(leasing):
    return next(iter(leasing.db.execute.await_args.args[0].compile().params.values()))


@pytest.mark.asyncio
async def test_an_orgless_platform_admin_gets_the_workspace_keyed_on_their_user_id(leasing):
    _users(leasing, True)

    directory = await session_workspace.user_workspace(ADMIN_ID, None, "h-1")

    kwargs = leasing.taken.await_args.kwargs
    assert kwargs["owner"] == f"user:{ADMIN_ID}" and kwargs["company_id"] == ADMIN_WORKSPACE_COMPANY
    expected = session_workspace_path(leasing.root, ADMIN_WORKSPACE_COMPANY, f"user:{ADMIN_ID}")
    assert directory == expected and Path(directory).is_relative_to(leasing.root / str(ADMIN_WORKSPACE_COMPANY))
    assert _asked_user_id(leasing) == uuid.UUID(ADMIN_ID)


@pytest.mark.asyncio
async def test_an_orgless_non_admin_is_still_refused(leasing):
    _users(leasing, False)

    with pytest.raises(WorkspaceUnavailable):
        await session_workspace.user_workspace(ADMIN_ID, None, "h-1")

    leasing.taken.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_admin_whose_status_cannot_be_read_is_refused_not_trusted(leasing):
    leasing.db.execute = AsyncMock(side_effect=OSError("database down"))

    with pytest.raises(WorkspaceUnavailable):
        await session_workspace.user_workspace(ADMIN_ID, None, "h-1")


@pytest.mark.asyncio
async def test_an_admin_with_an_organisation_still_gets_the_company_workspace(leasing):
    _users(leasing, True)

    await session_workspace.user_workspace(ADMIN_ID, COMPANY, "h-1")

    assert leasing.taken.await_args.kwargs["company_id"] == uuid.UUID(COMPANY)
    leasing.db.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_client_supplied_company_or_user_field_cannot_redirect_the_admin_workspace(leasing):
    _users(leasing, True)
    other = str(uuid.uuid4())
    metadata = {
        WORKSPACE_KEY: "/elsewhere",
        REFUSAL_KEY: "x",
        "org_id": COMPANY,
        "company_id": COMPANY,
        "user_id": other,
    }

    directory = await session_workspace.stamp_workspace(None, None, (None, ADMIN_ID, None), "h-1", metadata)

    assert directory == session_workspace_path(leasing.root, ADMIN_WORKSPACE_COMPANY, f"user:{ADMIN_ID}")
    assert metadata[WORKSPACE_KEY] == directory and REFUSAL_KEY not in metadata
    assert _asked_user_id(leasing) == uuid.UUID(ADMIN_ID)


@pytest.mark.asyncio
async def test_the_user_terminal_of_an_orgless_admin_starts_in_the_admin_workspace(leasing, pty_manager):
    _users(leasing, True)
    terminal = TerminalWebSocket(
        MagicMock(),
        "t-1",
        SecurityLevel.STANDARD,
        conversation_id=None,
        owner="root",
        org_id=None,
        principal_id=ADMIN_ID,
    )
    terminal.chat_history_manager = None
    terminal.send_message = AsyncMock()

    await terminal._init_pty_process()

    cwd = pty_manager.create_session.call_args.kwargs["initial_cwd"]
    assert Path(cwd).is_relative_to(leasing.root / str(ADMIN_WORKSPACE_COMPANY))
    assert leasing.taken.await_args.kwargs["owner"] == f"user:{ADMIN_ID}"


@pytest.mark.asyncio
async def test_the_user_terminal_of_an_orgless_non_admin_has_no_shell(leasing, pty_manager):
    _users(leasing, False)
    terminal = TerminalWebSocket(
        MagicMock(),
        "t-1",
        SecurityLevel.STANDARD,
        conversation_id=None,
        owner="bob",
        org_id=None,
        principal_id=ADMIN_ID,
    )
    terminal.chat_history_manager = None

    await terminal._init_pty_process()

    pty_manager.create_session.assert_not_called()


@pytest.mark.asyncio
async def test_a_malformed_principal_id_is_refused_without_a_database_query(leasing):
    _users(leasing, True)

    with pytest.raises(WorkspaceUnavailable):
        await session_workspace.user_workspace("not-a-uuid", None, "h-1")

    leasing.db.execute.assert_not_awaited()
    leasing.taken.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_principal_with_no_user_row_is_refused(leasing):
    _users(leasing, None)

    with pytest.raises(WorkspaceUnavailable):
        await session_workspace.user_workspace(ADMIN_ID, None, "h-1")

    leasing.taken.assert_not_awaited()


def _renewals(leasing):
    return {
        (call.kwargs["company_id"], call.kwargs["holder"])
        for call in leasing.taken.await_args_list
        if call.kwargs["renew_only"]
    }


@pytest.mark.asyncio
async def test_one_users_admin_and_company_leases_are_each_renewed_and_released_apart(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    _users(leasing, True)
    company = uuid.UUID(COMPANY)
    admin_key, org_key = (ADMIN_WORKSPACE_COMPANY, f"user:{ADMIN_ID}"), (company, f"user:{ADMIN_ID}")
    await session_workspace.user_workspace(ADMIN_ID, None, "h-admin")
    await session_workspace.user_workspace(ADMIN_ID, COMPANY, "h-org")
    leasing.taken.reset_mock()

    await eventually(lambda: _renewals(leasing) == {(ADMIN_WORKSPACE_COMPANY, "h-admin"), (company, "h-org")})

    assert _renewals(leasing) == {(ADMIN_WORKSPACE_COMPANY, "h-admin"), (company, "h-org")}
    await session_workspace.release_workspace_hold(f"user:{ADMIN_ID}", "h-admin")
    assert leasing.released.await_args.kwargs["company_id"] == ADMIN_WORKSPACE_COMPANY
    assert admin_key not in session_workspace._heartbeats and not session_workspace._heartbeats[org_key].done()
    leasing.taken.reset_mock()

    await eventually(lambda: _renewals(leasing) == {(company, "h-org")})

    assert _renewals(leasing) == {(company, "h-org")}


@pytest.mark.asyncio
async def test_a_hold_this_worker_never_recorded_is_released_on_every_lease_of_the_owner(leasing):
    await session_workspace.release_workspace_hold("chat:elsewhere", "agent:s-9")

    assert leasing.released.await_args.args[1:] == ("chat:elsewhere", "agent:s-9", SESSION_RELEASE_REASON)
    assert leasing.released.await_args.kwargs == {"company_id": None}


@pytest.mark.asyncio
async def test_a_failed_unrecorded_release_never_fails_the_close_and_is_retried_until_it_lands(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    leasing.released.side_effect = [RuntimeError("database is down"), None]

    await session_workspace.release_workspace_hold("chat:elsewhere", "agent:s-9")

    assert session_workspace._pending_unscoped == {"chat:elsewhere": {"agent:s-9"}}
    assert not session_workspace._holders and not session_workspace._heartbeats and not session_workspace._retries
    await asyncio.wait_for(session_workspace._unscoped_retries["chat:elsewhere"], 5)
    assert leasing.released.await_count == 2 and leasing.released.await_args.kwargs == {"company_id": None}
    assert not session_workspace._pending_unscoped


@pytest.mark.asyncio
async def test_a_release_racing_an_in_flight_take_of_the_same_holder_waits_for_it_and_lets_it_go(leasing, monkeypatch):
    company, order = uuid.UUID(COMPANY), []
    real_take, gate, entered = session_workspace._take_lease, asyncio.Event(), asyncio.Event()

    async def slow_take(*args, **kwargs):
        lease = await real_take(*args, **kwargs)  # the database lease is taken ...
        order.append("taken")
        entered.set()
        await gate.wait()  # ... but the holder is not yet recorded
        return lease

    async def released(*args, **kwargs):
        order.append("released")

    monkeypatch.setattr(session_workspace, "_take_lease", slow_take)
    leasing.released.side_effect = released
    take = asyncio.create_task(session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1"))
    await eventually(entered.is_set, watch=take)  # a task that fails first reports why, not a hang
    release = asyncio.create_task(session_workspace.release_workspace_hold("chat:conv-1", "agent:s-1"))
    await drain_event_loop()

    assert not release.done() and order == ["taken"], "the release waits for the take: it is not run under it"
    gate.set()
    await asyncio.gather(take, release)

    assert order == ["taken", "released"] and leasing.released.await_args.kwargs == {"company_id": company}
    assert not session_workspace._holders and not session_workspace._heartbeats


@pytest.mark.asyncio
async def test_a_take_on_another_company_waits_for_a_release_of_the_same_owner_in_flight(leasing):
    owner, company = f"user:{ADMIN_ID}", uuid.UUID(COMPANY)
    _users(leasing, True)
    await session_workspace.user_workspace(ADMIN_ID, COMPANY, "h-org")
    gate, started = asyncio.Event(), asyncio.Event()

    async def slow_release(*args, **kwargs):
        started.set()
        await gate.wait()

    leasing.released.side_effect = slow_release
    release = asyncio.create_task(session_workspace.release_workspace_hold(owner, "h-org"))
    await eventually(started.is_set, watch=release)  # a task that fails first reports why, not a hang
    take = asyncio.create_task(session_workspace.user_workspace(ADMIN_ID, None, "h-admin"))  # the other company
    await drain_event_loop()

    assert not take.done(), "one lock per owner: a take of the same owner waits for the release in flight"
    gate.set()
    await asyncio.gather(release, take)

    assert session_workspace._holders == {(ADMIN_WORKSPACE_COMPANY, owner): {"h-admin"}}
    assert (company, owner) not in session_workspace._holders


@pytest.mark.asyncio
async def test_the_unscoped_retry_waits_for_a_take_in_flight_then_skips_the_holder_it_recorded(leasing, monkeypatch):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    real_take, gate, entered = session_workspace._take_lease, asyncio.Event(), asyncio.Event()
    owner, key = f"user:{ADMIN_ID}", (ADMIN_WORKSPACE_COMPANY, f"user:{ADMIN_ID}")

    async def slow_take(*args, **kwargs):
        lease = await real_take(*args, **kwargs)
        entered.set()
        await gate.wait()
        return lease

    monkeypatch.setattr(session_workspace, "_take_lease", slow_take)
    _users(leasing, True)
    session_workspace._pending_unscoped[owner] = {"h-1"}  # a failed unscoped release is queued for this holder
    take = asyncio.create_task(session_workspace.user_workspace(ADMIN_ID, None, "h-1"))  # key B, in flight
    await eventually(entered.is_set, watch=take)  # a task that fails first reports why, not a hang
    retry = asyncio.create_task(session_workspace._retry_unscoped(owner))
    await drain_event_loop()

    assert not retry.done() and not leasing.released.await_count, "the retry waits for the take of the same owner"
    gate.set()
    await asyncio.gather(take, retry)

    assert not leasing.released.await_count, "the retry saw the re-taken holder and skipped it"
    assert "h-1" in session_workspace._holders[key] and not session_workspace._pending_unscoped


@pytest.mark.asyncio
async def test_a_holder_taken_again_after_its_unscoped_release_failed_is_not_stripped_by_the_retry(
    leasing, monkeypatch
):
    monkeypatch.setattr(session_workspace, "HEARTBEAT_INTERVAL_S", 0.01)
    owner, key = "chat:conv-1", (uuid.UUID(COMPANY), "chat:conv-1")
    leasing.released.side_effect = RuntimeError("database is down")
    await session_workspace.release_workspace_hold(owner, "agent:s-1")
    assert session_workspace._pending_unscoped == {owner: {"agent:s-1"}}

    await session_workspace.conversation_workspace(Chats(COMPANY), "conv-1", ALICE, "agent:s-1")

    assert not session_workspace._pending_unscoped and owner not in session_workspace._unscoped_retries
    session_workspace._pending_unscoped[owner] = {"agent:s-1"}  # the retry already had it queued: it must still skip it
    await session_workspace._retry_unscoped(owner)
    leasing.taken.reset_mock()
    await eventually(lambda: any(call.kwargs["renew_only"] for call in leasing.taken.await_args_list))

    assert leasing.released.await_count == 1, "only the first, failed attempt: the retry never released the live hold"
    assert "agent:s-1" in session_workspace._holders[key] and not session_workspace._heartbeats[key].done()
    assert any(call.kwargs["renew_only"] for call in leasing.taken.await_args_list), "its beat keeps renewing"
