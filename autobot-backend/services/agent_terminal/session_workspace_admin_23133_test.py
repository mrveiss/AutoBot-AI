# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A platform admin with no organisation gets a workspace keyed on their user id, never a refusal (#23133)."""

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.schemas_terminal import SecurityLevel
from api.terminal_handlers import TerminalWebSocket
from llc.services.workspace_lease import session_workspace_path
from services.agent_terminal import session_workspace
from services.agent_terminal.models import REFUSAL_KEY, WORKSPACE_KEY
from services.agent_terminal.session_workspace import ADMIN_WORKSPACE_COMPANY, WorkspaceUnavailable
from services.agent_terminal.workspace_23105_support import COMPANY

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
    assert directory == expected and directory.startswith(str(leasing.root / str(ADMIN_WORKSPACE_COMPANY)))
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
    assert cwd.startswith(str(leasing.root / str(ADMIN_WORKSPACE_COMPANY)))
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

    await asyncio.sleep(0.1)

    assert _renewals(leasing) == {(ADMIN_WORKSPACE_COMPANY, "h-admin"), (company, "h-org")}
    await session_workspace.release_workspace_hold(f"user:{ADMIN_ID}", "h-admin")
    assert leasing.released.await_args.kwargs["company_id"] == ADMIN_WORKSPACE_COMPANY
    assert admin_key not in session_workspace._heartbeats and not session_workspace._heartbeats[org_key].done()
    leasing.taken.reset_mock()

    await asyncio.sleep(0.1)

    assert _renewals(leasing) == {(company, "h-org")}
