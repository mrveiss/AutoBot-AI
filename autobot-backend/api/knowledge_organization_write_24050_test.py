# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Knowledge can be filed only for one's own organization, one below it, or by a platform-wide admin (#24050)."""

from __future__ import annotations

import json
import uuid
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import knowledge as knowledge_routes
from api import knowledge_collaboration, knowledge_maintenance, knowledge_mcp
from knowledge.bulk import BulkOperationsMixin
from knowledge.organization_write import organization_checked_writes, require_writable_organization
from knowledge.write_scope import KbWriteDenied, caller_write_scope
from module_connections import connections
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse
from tests.helpers._storing_kb import StoringFakeKB

OWN, BELOW, OTHER = (str(uuid.UUID(int=n)) for n in range(1, 4))
ADMIN = {"user_id": str(uuid.UUID(int=10)), "role": "admin", "org_id": OWN, "auth_method": "jwt"}
NO_ORGANIZATION = {**ADMIN, "org_id": None}
PLATFORM_WIDE = {**ADMIN, "user_id": str(uuid.UUID(int=11))}


@pytest.fixture(autouse=True)
def rules(monkeypatch):
    """The module's rule knows one company below ``OWN``; one user carries the stored platform-wide flag."""

    async def is_below(own, named):
        return (own, named) == (OWN, BELOW)

    async def is_platform_admin(_session, user_id):
        return user_id == PLATFORM_WIDE["user_id"]

    monkeypatch.setattr(connections, "provider", lambda _point: is_below)
    monkeypatch.setattr("user_management.platform_admin.is_platform_admin", is_platform_admin)


async def _allowed(user, organization) -> bool:
    try:
        await require_writable_organization(user, organization)
    except HTTPException as refused:
        assert refused.status_code == 403
        return False
    return True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user", "organization", "allowed"),
    [
        (ADMIN, OWN, True),
        (ADMIN, uuid.UUID(OWN).hex, False),  # stored as sent, this spelling would match no member
        (ADMIN, BELOW, True),
        (ADMIN, OTHER, False),
        (ADMIN, "not-an-id", False),
        ({**ADMIN, "org_id": BELOW}, OWN, False),
        (NO_ORGANIZATION, OTHER, False),
        (None, OTHER, False),
        (PLATFORM_WIDE, OTHER, True),
        ({**ADMIN, "role": "superadmin"}, OTHER, True),
        (ADMIN, None, True),
        (NO_ORGANIZATION, "", True),
    ],
)
async def test_who_may_name_which_organization(user, organization, allowed) -> None:
    assert await _allowed(user, organization) is allowed


@pytest.mark.asyncio
async def test_without_a_usable_module_only_ones_own_organization_is_left(monkeypatch) -> None:
    monkeypatch.setattr(connections, "provider", lambda _point: None)
    assert await _allowed(ADMIN, OWN)
    assert not await _allowed(ADMIN, BELOW)


def _signed_in(module, user):
    return patch.object(
        module, "get_auth_middleware", return_value=MagicMock(get_user_from_request=MagicMock(return_value=user))
    )


async def _add_text(kb, user, organization):
    body = {"text": "The relay restarts at three.", "organization_id": organization}
    with (
        _signed_in(knowledge_routes, user),
        patch.object(knowledge_routes, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(knowledge_routes, "audit_record", MagicMock()),
    ):
        request = SimpleNamespace(app=None, client=None)
        await knowledge_routes.add_text_to_knowledge(admin_check=True, request=body, req=request)
    return kb.add_document


async def _mcp_add(kb, user, organization):
    request = SimpleNamespace(content="c", metadata={"organization_id": organization}, source="mcp")
    with patch.object(knowledge_mcp, "get_knowledge_base_async", AsyncMock(return_value=kb)):
        await knowledge_mcp.mcp_add_to_knowledge_base(request, current_user=user)
    return kb.add_document


async def _edit_fact(kb, user, organization):
    request = SimpleNamespace(content=None, category=None, metadata={"organization_id": organization})
    with (
        _signed_in(knowledge_maintenance, user),
        patch.object(knowledge_maintenance, "_get_kb_with_method", AsyncMock(return_value=kb)),
    ):
        await knowledge_maintenance.update_fact(admin_check=True, fact_id="f1", request=request, req=MagicMock())
    return kb.update_fact


async def _set_permissions(kb, user, organization, visibility="group"):
    request = SimpleNamespace(visibility=visibility, organization_id=organization, group_ids=[])
    mod, stored = knowledge_collaboration, {"owner_id": user["user_id"]}
    kb.ownership_manager.drop_lists_not_in_force = AsyncMock()
    with (
        patch.object(mod, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(mod, "_fetch_and_verify_owner", AsyncMock(return_value=stored)),
        patch.object(mod, "_write_fact_metadata", kb.write),
    ):
        await mod.update_knowledge_permissions("f1", request, MagicMock(), current_user=user)
    return kb.write


async def _show_to_organization(kb, user, organization):
    return await _set_permissions(kb, user, organization, visibility="organization")


@pytest.mark.asyncio
@pytest.mark.parametrize(("named", "stored"), [(None, OWN), (OWN, OWN), (BELOW, BELOW)])
async def test_knowledge_is_shown_to_the_organization_that_was_named(named, stored) -> None:
    """The caller's own took the place of a named one, without a word."""
    kb = MagicMock(write=AsyncMock())
    write = await _show_to_organization(kb, ADMIN, named)
    assert write.await_args.args[-1]["organization_id"] == stored


@pytest.mark.asyncio
async def test_without_an_organization_none_can_be_meant() -> None:
    kb = MagicMock(write=AsyncMock())
    with pytest.raises(HTTPException) as refused:
        await _show_to_organization(kb, NO_ORGANIZATION, None)
    assert refused.value.status_code == 403 and not kb.write.await_count


@pytest.mark.asyncio
@pytest.mark.parametrize("route", [_add_text, _mcp_add, _edit_fact, _set_permissions, _show_to_organization])
@pytest.mark.parametrize(
    ("user", "organization", "allowed"),
    [
        (ADMIN, OWN, True),
        (ADMIN, BELOW, True),
        (PLATFORM_WIDE, OTHER, True),
        (ADMIN, OTHER, False),
        ({**ADMIN, "org_id": BELOW}, OWN, False),
        (NO_ORGANIZATION, OTHER, False),
    ],
    ids=["own", "below", "platform-wide admin", "unrelated", "parent", "no organization"],
)
async def test_each_route_that_takes_an_organization_asks_first(route, user, organization, allowed) -> None:
    stored = {"status": "success", "fact_id": "f1"}
    writes = {name: AsyncMock(return_value=stored) for name in ("add_document", "update_fact", "write")}
    kb = MagicMock(**writes)
    if allowed:
        (await route(kb, user, organization)).assert_awaited_once()
        return
    with pytest.raises(HTTPException) as refused:
        await route(kb, user, organization)
    assert refused.value.status_code == 403
    assert not any(write.await_count for write in writes.values())


class _ImportingKB(StoringFakeKB, BulkOperationsMixin):
    """The real import over the real ``store_fact``, in ``KnowledgeBase``'s order: the import has a stub of it."""


@pytest.mark.asyncio
async def test_an_import_stores_only_what_its_sender_may_file() -> None:
    facts = [{"content": f"fact for {name}", "metadata": {"organization_id": name}} for name in (OWN, BELOW, OTHER)]
    options = dict(validate_only=False, skip_duplicates=True, overwrite_existing=False, default_category="imported")
    request = SimpleNamespace(format=SimpleNamespace(value="json"), **options)

    with _ImportingKB().rows_patched() as kb:
        with (
            _signed_in(knowledge_maintenance, ADMIN),
            patch.object(knowledge_maintenance, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        ):
            answer = await knowledge_maintenance.import_knowledge(True, request, MagicMock(), json.dumps(facts))
        await kb.store_fact("the system's own", {"organization_id": OTHER})  # the check ended with the import
        named = {(row["content"], row["metadata"]["organization_id"]) for row in kb.rows.values()}

    assert named == {(f"fact for {OWN}", OWN), (f"fact for {BELOW}", BELOW), ("the system's own", OTHER)}
    assert (answer["imported"], len(answer["errors"])) == (2, 1)


def _scope(user):
    return caller_write_scope(user["user_id"], user["org_id"], user["role"])


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [_scope, organization_checked_writes])
async def test_the_store_itself_refuses_an_unrelated_organization(scope) -> None:
    """What stops a task or a tool whose metadata no route has looked at."""
    with StoringFakeKB().rows_patched() as kb:
        with scope(ADMIN):
            with pytest.raises(KbWriteDenied):
                await kb.store_fact("text", {"organization_id": OTHER})
        assert kb.rows == {}
        with scope(PLATFORM_WIDE):
            await kb.store_fact("text", {"organization_id": OTHER})
        assert len(kb.rows) == 1


@pytest.mark.asyncio
async def test_a_member_who_names_another_organization_still_files_under_their_own() -> None:
    with StoringFakeKB().rows_patched() as kb:
        with _scope({**ADMIN, "role": "user"}):
            await kb.store_fact("text", {"organization_id": OTHER})
        assert [row["metadata"]["organization_id"] for row in kb.rows.values()] == [OWN]


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [_scope, lambda _user: nullcontext()])
async def test_a_refused_edit_changes_nothing(scope) -> None:
    """The refusal comes before the duplicate key of the new text is written."""
    kb = StoringFakeKB()
    kb.ownership_manager = None  # its indexes are not the question here
    kb._read_fact_for_write = AsyncMock(return_value=({"content": "old"}, {}))
    kb._refresh_content_hash = AsyncMock()
    kb._durable_update_or_adopt = AsyncMock(return_value=True)
    with scope(ADMIN):
        answer = await kb.update_fact("f1", content="new", metadata={"organization_id": OTHER})

    refused = scope is _scope
    assert (answer["status"] == "error") is refused
    assert kb._refresh_content_hash.await_count == kb._durable_update_or_adopt.await_count == int(not refused)
