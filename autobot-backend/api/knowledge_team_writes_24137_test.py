# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24137: every write takes only the caller's own teams, and any ownership write orphans cached answers."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from api import knowledge as knowledge_routes
from api import knowledge_collaboration as collab
from api import knowledge_maintenance, knowledge_mcp
from api import knowledge_ownership as ownership_api
from api.schemas_knowledge import UpdatePermissionsRequest
from api.schemas_knowledge_share import MAX_SHARE_IDS
from knowledge import retrieval_invalidation, tenant_groups
from knowledge._composed import KnowledgeBase
from knowledge.acl_epoch import ACL_EPOCH_KEY
from knowledge.facts import FactsMixin
from knowledge.organization_write import organization_checked_writes
from knowledge.retrieval_invalidation import invalidates_retrieval_caches
from knowledge.write_scope import KbWriteDenied, caller_write_scope
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse
from tests.helpers._storing_kb import StoringFakeKB

_ORG, _OTHER_ORG, _TEAM, _OTHER_TEAM = (str(uuid.UUID(int=n)) for n in range(1, 5))
_TEAM_ORGS = {_TEAM: _ORG, _OTHER_TEAM: _OTHER_ORG}
_ADMIN = {"user_id": str(uuid.UUID(int=10)), "role": "admin", "org_id": _ORG, "auth_method": "jwt"}
_PLATFORM_WIDE = {**_ADMIN, "user_id": str(uuid.UUID(int=11))}
_GET_TEAM = "autobot_shared.user_management.team_service.TeamService.get_team"


@asynccontextmanager
async def _no_session():
    yield MagicMock()


async def _team_of_organisation(service, team_id):
    return MagicMock() if _TEAM_ORGS.get(str(team_id)) == str(service.context.org_id) else None


async def _is_platform_admin(_session, user_id):
    return user_id == _PLATFORM_WIDE["user_id"]


@pytest.fixture(autouse=True)
def team_table():
    with (
        patch(_GET_TEAM, _team_of_organisation),
        patch("user_management.database.db_session_context", _no_session),
        patch("user_management.platform_admin.is_platform_admin", _is_platform_admin),
    ):
        yield


def _adding_kb():
    return MagicMock(add_document=AsyncMock(return_value={"status": "success", "fact_id": "f1"}))


async def _add_text(kb, user, team):
    body = {"text": "The relay restarts at three.", "visibility": "group", "group_ids": [team]}
    middleware = MagicMock(get_user_from_request=MagicMock(return_value=user))
    with (
        patch.object(knowledge_routes, "get_auth_middleware", return_value=middleware),
        patch.object(knowledge_routes, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(knowledge_routes, "audit_record", MagicMock()),
    ):
        request = SimpleNamespace(app=None, client=None)
        await knowledge_routes.add_text_to_knowledge(admin_check=True, request=body, req=request)


async def _mcp_add(kb, user, team):
    request = SimpleNamespace(content="c", metadata={"group_ids": [team]}, source="mcp")
    with patch.object(knowledge_mcp, "get_knowledge_base_async", AsyncMock(return_value=kb)):
        await knowledge_mcp.mcp_add_to_knowledge_base(request, current_user=user)


_ADDS = pytest.mark.parametrize("add", [_add_text, _mcp_add], ids=["add_text", "mcp"])


@pytest.mark.asyncio
@_ADDS
@pytest.mark.parametrize("team", [_OTHER_TEAM, "not-an-id"])
async def test_an_added_entry_names_no_team_outside_the_organisation(add, team):
    kb = _adding_kb()

    with pytest.raises(HTTPException) as refused:
        await add(kb, _ADMIN, team)

    assert (refused.value.status_code, refused.value.detail) == (404, "Team not found")
    kb.add_document.assert_not_awaited()


@pytest.mark.asyncio
@_ADDS
@pytest.mark.parametrize("user,team", [(_ADMIN, _TEAM), (_PLATFORM_WIDE, _OTHER_TEAM)], ids=["own", "platform"])
async def test_an_added_entry_keeps_a_team_its_author_may_name(add, user, team):
    kb = _adding_kb()

    await add(kb, user, team)

    kb.add_document.assert_awaited_once()


def _writing_kb(result: dict):
    """``update_fact`` under the hook that ``KnowledgeBase`` puts on it, answering *result*."""

    async def update_fact(**_fact):
        return result

    kb = MagicMock(update_fact=invalidates_retrieval_caches("fact_updated")(update_fact))
    kb.get_fact = MagicMock(return_value={"metadata": {"owner_id": "u1", "visibility": "shared"}})
    kb.ownership_manager.check_access = AsyncMock(return_value=True)
    kb.ownership_manager.drop_lists_not_in_force = AsyncMock()
    kb.ownership_manager.unshare_fact = AsyncMock(return_value={"owner_id": "u1", "visibility": "private"})
    return kb


async def _permissions_route(kb):
    body = SimpleNamespace(visibility="private", organization_id=None, group_ids=None)
    with (
        patch.object(collab, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(collab, "_fetch_and_verify_owner", AsyncMock(return_value={"owner_id": "u1"})),
    ):
        await collab.update_knowledge_permissions("f1", body, MagicMock(), {"user_id": "u1"})


async def _unshare_route(kb):
    with (
        patch.object(collab, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(collab, "_authorize_share_write", AsyncMock(return_value={"owner_id": "u1"})),
    ):
        await collab.unshare_knowledge("f1", "u2", MagicMock(), {"user_id": "u1"}, entity_type="user")


async def _visibility_route(kb):
    request = MagicMock()
    with (
        patch.object(ownership_api, "get_or_create_knowledge_base", autospec=True, return_value=kb),
        patch.object(ownership_api, "resolve_human_user", autospec=True, return_value={"user_id": "u1"}),
    ):
        body = SimpleNamespace(visibility="private")
        await ownership_api.update_fact_visibility("f1", body, request, _={})


async def _edit_route(kb, metadata=None, user=_ADMIN):
    request = SimpleNamespace(content=None, category=None, metadata=metadata or {"visibility": "private"})
    middleware = MagicMock(get_user_from_request=MagicMock(return_value=user))
    with (
        patch.object(knowledge_maintenance, "get_auth_middleware", return_value=middleware),
        patch.object(knowledge_maintenance, "_get_kb_with_method", AsyncMock(return_value=kb)),
    ):
        await knowledge_maintenance.update_fact(admin_check=True, fact_id="f1", request=request, req=MagicMock())


_STALE = {"status": "error", "message": "stored, search is stale", "search_stale": True}
_OUTCOMES = [{"status": "success"}, _STALE, {"status": "error", "message": "Knowledge operation failed"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", [_permissions_route, _unshare_route, _visibility_route, _edit_route])
@pytest.mark.parametrize("result", _OUTCOMES, ids=["success", "search_stale", "error"])
async def test_the_access_epoch_is_raised_however_the_write_ends(route, result):
    client = MagicMock(set=AsyncMock())

    with patch.object(retrieval_invalidation, "get_async_redis_client", AsyncMock(return_value=client)):
        if result["status"] == "success":
            await route(_writing_kb(result))
        else:
            with pytest.raises(HTTPException):
                await route(_writing_kb(result))

    assert [call.args[0] for call in client.set.await_args_list] == [ACL_EPOCH_KEY]


@pytest.mark.asyncio
@pytest.mark.parametrize("team", [_OTHER_TEAM, "not-an-id"])
async def test_an_edit_names_no_team_outside_the_organisation(team):
    kb = MagicMock(update_fact=AsyncMock(return_value={"status": "success"}))

    with pytest.raises(HTTPException) as refused:
        await _edit_route(kb, {"group_ids": [team]})

    assert (refused.value.status_code, refused.value.detail) == (404, "Team not found")
    kb.update_fact.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("user,team", [(_ADMIN, _TEAM), (_PLATFORM_WIDE, _OTHER_TEAM)], ids=["own", "platform"])
async def test_an_edit_keeps_a_team_its_sender_may_name(user, team):
    kb = MagicMock(update_fact=AsyncMock(return_value={"status": "success"}))

    await _edit_route(kb, {"group_ids": [team]}, user)

    kb.update_fact.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope",
    [organization_checked_writes, lambda user: caller_write_scope(user["user_id"], user["org_id"], user["role"])],
    ids=["import", "tool"],
)
async def test_the_store_itself_refuses_a_team_outside_the_organisation(scope):
    """What holds an import, a task or a tool, whose metadata no route has looked at."""
    with StoringFakeKB().rows_patched() as kb:
        with scope(_ADMIN):
            with pytest.raises(KbWriteDenied):
                await kb.store_fact("text", {"group_ids": [_OTHER_TEAM]})
            assert kb.rows == {}
            await kb.store_fact("text", {"group_ids": [_TEAM]})
        with scope(_PLATFORM_WIDE):
            await kb.store_fact("another text", {"group_ids": [_OTHER_TEAM]})

        assert len(kb.rows) == 2


def test_the_permissions_request_caps_the_teams_it_names():
    UpdatePermissionsRequest(visibility="group", group_ids=[_TEAM] * MAX_SHARE_IDS)
    with pytest.raises(ValidationError):
        UpdatePermissionsRequest(visibility="group", group_ids=[_TEAM] * (MAX_SHARE_IDS + 1))


_NO_ORGANIZATION = {**_ADMIN, "org_id": None}


@pytest.mark.asyncio
@_ADDS
async def test_a_writer_without_an_organisation_adds_no_team_entry(add):
    kb = _adding_kb()

    with pytest.raises(HTTPException) as refused:
        await add(kb, _NO_ORGANIZATION, _TEAM)

    assert refused.value.status_code == 404
    kb.add_document.assert_not_awaited()
    with StoringFakeKB().rows_patched() as store:
        with organization_checked_writes(_NO_ORGANIZATION), pytest.raises(KbWriteDenied):
            await store.store_fact("text", {"group_ids": [_TEAM]})
        assert store.rows == {}


def _editing_kb(stored_teams: list):
    kb = StoringFakeKB()
    kb.ownership_manager = None  # its indexes are not the question here
    kb._read_fact_for_write = AsyncMock(return_value=({"content": "old"}, {"group_ids": list(stored_teams)}))
    kb._refresh_content_hash = AsyncMock()
    kb._durable_update_or_adopt = AsyncMock(return_value=True)
    return kb


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored,change,written",
    [
        ([], {"group_ids": [_OTHER_TEAM]}, False),
        ([_OTHER_TEAM], None, True),
        ([_OTHER_TEAM], {"group_ids": [_OTHER_TEAM]}, True),
        ([_OTHER_TEAM], {"group_ids": f"{_OTHER_TEAM},{_TEAM}"}, True),
        ([_TEAM], {"group_ids": [_TEAM, _OTHER_TEAM]}, False),
    ],
    ids=["foreign", "text only", "held", "held and own", "new foreign"],
)
async def test_an_edit_in_the_store_is_asked_only_about_new_teams(stored, change, written):
    kb = _editing_kb(stored)

    with organization_checked_writes(_ADMIN):
        answer = await kb.update_fact("f1", content="new", metadata=change)

    assert (answer["status"] == "success") is written
    assert kb._durable_update_or_adopt.await_count == int(written)


@pytest.mark.asyncio
async def test_a_newly_named_team_is_stored_in_the_spelling_memberships_use():
    spelled = _TEAM.replace("-", "")

    with StoringFakeKB().rows_patched() as kb:
        with organization_checked_writes(_ADMIN):
            await kb.store_fact("text", {"group_ids": [spelled]})
        assert [row["metadata"]["group_ids"] for row in kb.rows.values()] == [[_TEAM]]

    editing = _editing_kb([])
    with organization_checked_writes(_ADMIN):
        await editing.update_fact("f1", content="new", metadata={"group_ids": [spelled]})
    assert editing._durable_update_or_adopt.await_args.args[2]["group_ids"] == [_TEAM]


@pytest.mark.asyncio
async def test_a_team_the_entry_already_holds_keeps_its_stored_spelling():
    held = _TEAM.replace("-", "")
    kb = _editing_kb([held])

    with organization_checked_writes(_ADMIN):
        await kb.update_fact("f1", content="new", metadata={"group_ids": [held]})

    assert kb._durable_update_or_adopt.await_args.args[2]["group_ids"] == [held]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value,allowed",
    [(f"{_TEAM}, {_TEAM}", True), (f'["{_TEAM}"]', True), (f"{_TEAM},{_OTHER_TEAM}", False)],
    ids=["comma-joined", "json", "one foreign"],
)
async def test_team_ids_sent_as_a_string_are_judged_by_the_ids(value, allowed):
    assert await tenant_groups.all_teams_of_organization(value, _ORG) is allowed


def test_the_knowledge_base_class_raises_the_access_epoch_after_update_fact():
    assert KnowledgeBase.update_fact.__wrapped__ is FactsMixin.update_fact
