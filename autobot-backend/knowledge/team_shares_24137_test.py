# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24137: a fact shared with a team reaches the team's members, and sharing takes access from nobody.

The real ``KnowledgeOwnership``, team lookup cache and routes run over an in-memory store; only the
team-service query, the membership epoch and the database session are scripted.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from cachetools import TTLCache
from fastapi import HTTPException

from agents import npu_code_search_reader
from api import knowledge_collaboration as collab
from api import knowledge_rag
from api import knowledge_search_scoped as scoped
from api.knowledge_lists_read_rules_16654_test import _by_scope, _ids, _Knowledge, _pages, _Store
from knowledge import tenant_groups
from knowledge.backends.where_filter import matches_where
from knowledge.entry_access import private_to_nobody
from knowledge.ingest_sanitize import merge_update_metadata
from knowledge.ownership_index import reindex_ownership
from knowledge.search_filters import (
    build_chromadb_permission_filter,
    filter_for_principal,
    filter_search_results_by_permission,
    kb_principal,
    kb_principal_from_tenant,
)
from services.orphan_repair_types import KnowledgeFactRepairer
from services.rag_visibility import cache_scope, resolve_reader
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse

_ORG = "11111111-1111-1111-1111-111111111111"
_TEAM = "77777777-7777-7777-7777-777777777777"
_OTHER_ORG = "22222222-2222-2222-2222-222222222222"
_OTHER_ORG_TEAM = "88888888-8888-8888-8888-888888888888"
_UNKNOWN_TEAM = "99999999-9999-9999-9999-999999999999"
_TEAM_ORGS = {_TEAM: _ORG, _OTHER_ORG_TEAM: _OTHER_ORG}
_GET_TEAM = "autobot_shared.user_management.team_service.TeamService.get_team"
_OWNER_ID = "aaaaaaaa-0000-0000-0000-000000000001"
_MEMBER_ID = "aaaaaaaa-0000-0000-0000-000000000002"
_FRIEND_ID = "aaaaaaaa-0000-0000-0000-000000000003"
_OUTSIDER_ID = "aaaaaaaa-0000-0000-0000-000000000004"


def _user(user_id, org_id=_ORG):
    return {"user_id": user_id, "org_id": org_id, "role": "user"}


_OWNER, _MEMBER, _FRIEND, _OUTSIDER = map(_user, (_OWNER_ID, _MEMBER_ID, _FRIEND_ID, _OUTSIDER_ID))


class _SharingStore(_Store):
    def srem(self, key, *members):
        self.sets[key].difference_update(members)

    async def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)


class _SharingKnowledge(_Knowledge):
    """Adds the two calls the share route makes: the fact read and the write that re-files it."""

    def __init__(self):
        super().__init__()
        self.store = _SharingStore()
        self.ownership_manager.redis_client = self.store

    def get_fact(self, fact_id):
        record = self.store.hashes.get(f"fact:{fact_id}")
        if not record:
            return None
        return {"id": fact_id, "content": record["content"], "metadata": json.loads(record["metadata"])}

    async def update_fact(self, fact_id, metadata):
        old = self.get_fact(fact_id)["metadata"]
        merged = dict(old)
        merge_update_metadata(merged, metadata)  # a merge, as update_fact does (#22348)
        await reindex_ownership(self.ownership_manager, fact_id, old, merged)
        self.write(fact_id, json.dumps(merged))
        return {"status": "success"}

    def hit(self, fact_id):
        return self.get_fact(fact_id)


class _Teams:
    """The team table and the organisation's membership epoch."""

    def __init__(self):
        self.of = {_MEMBER_ID: [_TEAM]}
        self.epoch = "one"
        self.fails = False
        self.asked = []

    async def lookup(self, session, user_id, org_id):
        self.asked.append(str(user_id))
        if self.fails:
            raise ConnectionError(f"database down for {user_id}")
        return tuple(self.of.get(str(user_id), []))

    async def read_epoch(self, org_id):
        return self.epoch

    def remove(self, user_id):
        self.of[user_id] = []
        self.epoch = "two"


@asynccontextmanager
async def _no_session():
    yield MagicMock()


async def _team_of_organisation(service, team_id):
    """``TeamService.get_team``: a team of the service's own organisation, else nothing."""
    return MagicMock() if _TEAM_ORGS.get(str(team_id)) == str(service.context.org_id) else None


@pytest.fixture
def teams():
    table = _Teams()
    with (
        patch.object(tenant_groups, "_cache", TTLCache(maxsize=16, ttl=3600)),
        patch.object(tenant_groups, "_failed", TTLCache(maxsize=16, ttl=3600)),
        patch(_GET_TEAM, _team_of_organisation),
        patch.object(tenant_groups, "_lookup_team_ids", table.lookup),
        patch.object(tenant_groups, "read_membership_epoch", table.read_epoch),
        patch("user_management.database.db_session_context", _no_session),
    ):
        yield table


@pytest_asyncio.fixture
async def knowledge():
    kb = _SharingKnowledge()
    for fact_id, visibility in (("f", "private"), ("f-org", "organization"), ("f-pub", "public")):
        await kb.file_fact(fact_id, _OWNER_ID, visibility, organization_id=_ORG)
    with (
        patch.object(collab, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch.object(scoped, "get_or_create_knowledge_base", AsyncMock(return_value=kb)),
    ):
        yield kb


async def _share(fact_id, user_ids=None, group_ids=None):
    body = SimpleNamespace(user_ids=user_ids, group_ids=group_ids)
    return await collab.share_knowledge(fact_id, body, MagicMock(), _OWNER)


async def _group_list(user):
    return _ids(await collab.get_group_knowledge(_TEAM, MagicMock(), user, _pages()))


async def _search(kb, user):
    kb.search = AsyncMock(return_value=[kb.hit("f")])
    body = SimpleNamespace(query="q", top_k=5, mode="vector")
    answer = await scoped._scoped_search_results(body, MagicMock(), user, is_admin=False)
    return [hit["id"] for hit in answer["results"]]


@pytest.mark.asyncio
async def test_a_member_sees_a_team_share_in_the_group_list_the_scope_list_and_the_search(knowledge, teams):
    await _share("f", group_ids=[_TEAM])

    assert await _group_list(_MEMBER) == ["f"]
    assert "f" in _ids(await _by_scope(_MEMBER))
    assert await _search(knowledge, _MEMBER) == ["f"]


@pytest.mark.asyncio
async def test_a_person_outside_the_team_sees_it_nowhere(knowledge, teams):
    await _share("f", group_ids=[_TEAM])

    with pytest.raises(HTTPException) as refused:
        await _group_list(_OUTSIDER)
    assert refused.value.status_code == 403
    assert "f" not in _ids(await _by_scope(_OUTSIDER))
    assert await _search(knowledge, _OUTSIDER) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("team_first", [True, False], ids=["team-then-person", "person-then-team"])
async def test_people_and_teams_both_read_whatever_the_order(knowledge, teams, team_first):
    steps = [{"group_ids": [_TEAM]}, {"user_ids": [_FRIEND_ID]}]
    for step in steps if team_first else reversed(steps):
        answer = await _share("f", **step)

    assert (answer["visibility"], answer["shared_with"], answer["group_ids"]) == ("shared", [_FRIEND_ID], [_TEAM])
    for reader in (_MEMBER, _FRIEND):
        assert await _search(knowledge, reader) == ["f"]
        assert "f" in _ids(await _by_scope(reader))
    assert await _group_list(_MEMBER) == ["f"]
    assert await _search(knowledge, _OUTSIDER) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fact_id,visibility", [("f-org", "organization"), ("f-pub", "public")])
async def test_sharing_with_a_team_never_narrows_a_wider_fact(knowledge, teams, fact_id, visibility):
    answer = await _share(fact_id, group_ids=[_TEAM])

    assert answer["visibility"] == visibility
    assert fact_id in _ids(await _by_scope(_OUTSIDER))


@pytest.mark.asyncio
async def test_the_next_read_after_a_removal_is_without_the_fact(knowledge, teams):
    await _share("f", group_ids=[_TEAM])
    assert await _search(knowledge, _MEMBER) == ["f"]
    before = await _cache_key()

    teams.remove(_MEMBER_ID)

    assert await _search(knowledge, _MEMBER) == []
    assert await _cache_key() != before  # a cached answer of the member is not served to them again
    with pytest.raises(HTTPException):
        await _group_list(_MEMBER)


async def _cache_key():
    with patch("services.rag_visibility.trusted_acl_epoch", AsyncMock(return_value="e")):
        return await cache_scope(kb_principal(_MEMBER))


@pytest.mark.asyncio
async def test_the_rag_and_chat_filter_reaches_a_team_member_and_nobody_else(knowledge, teams):
    await _share("f", group_ids=[_TEAM])
    hits = [knowledge.hit("f")]

    assert await filter_for_principal(hits, kb_principal(_MEMBER), knowledge.ownership_manager) == hits
    assert await filter_for_principal(hits, kb_principal(_OUTSIDER), knowledge.ownership_manager) == []


@pytest.mark.asyncio
async def test_a_failed_lookup_gives_no_teams_and_is_logged_once_without_ids(knowledge, teams, caplog):
    await _share("f", group_ids=[_TEAM])
    teams.fails = True

    with caplog.at_level("WARNING"):
        assert await _search(knowledge, _MEMBER) == []

    assert caplog.text.count("team-membership lookup failed") == 1
    assert _MEMBER_ID not in caplog.text


@pytest.mark.asyncio
async def test_a_sign_in_without_an_organisation_has_no_teams(knowledge, teams):
    await _share("f", group_ids=[_TEAM])

    assert await _search(knowledge, _user(_MEMBER_ID, org_id=None)) == []
    assert teams.asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize("visibility", ["shared", "group"])
async def test_the_store_filter_admits_a_share_and_the_result_filter_decides_who_reads_it(knowledge, visibility):
    """The store cannot test list membership, so it admits every share and the result filter decides."""
    hit = {"id": "f", "metadata": {"visibility": visibility, "owner_id": _OWNER_ID, "group_ids": [_TEAM]}}
    manager = knowledge.ownership_manager

    for user_id, team_ids, kept in ((_MEMBER_ID, [_TEAM], [hit]), (_OUTSIDER_ID, [], [])):
        where = await build_chromadb_permission_filter(user_id, _ORG, team_ids)
        assert matches_where(hit["metadata"], where)
        assert await filter_search_results_by_permission([hit], user_id, _ORG, team_ids, manager) == kept


@pytest.mark.asyncio
@pytest.mark.parametrize(("fact_org", "readable"), [(_ORG, True), (None, True), (_OTHER_ORG, False)])
async def test_a_stored_team_share_reaches_only_the_organisation_of_the_fact(knowledge, fact_org, readable):
    metadata = {"visibility": "shared", "owner_id": _OWNER_ID, "organization_id": fact_org, "group_ids": [_TEAM]}

    answer = await knowledge.ownership_manager.check_access("f", _MEMBER_ID, metadata, _ORG, [_TEAM])

    assert answer is readable


@pytest.mark.asyncio
async def test_a_team_named_on_a_shared_fact_keeps_it_out_of_the_orphans():
    metadata = {"visibility": "shared", "group_ids": [_TEAM]}

    assert await KnowledgeFactRepairer._share_held(MagicMock(), metadata) is True


def _leave_lists(kb, fact_id, visibility, **lists):
    """A stored record and its index entries still naming people or teams."""
    metadata = {"owner_id": _OWNER_ID, "visibility": visibility, "organization_id": _ORG, **lists}
    kb.write(fact_id, json.dumps(metadata))
    for user_id in lists.get("shared_with", []):
        kb.store.sadd(f"user:kb:shared:{user_id}", fact_id)
    for group_id in lists.get("group_ids", []):
        kb.store.sadd(f"group:kb:facts:{group_id}", fact_id)


@pytest.mark.asyncio
async def test_a_team_share_of_a_private_fact_does_not_bring_back_an_old_person(knowledge, teams):
    _leave_lists(knowledge, "f", "private", shared_with=[_FRIEND_ID])

    answer = await _share("f", group_ids=[_TEAM])

    assert (answer["shared_with"], answer["group_ids"]) == ([], [_TEAM])
    assert await _search(knowledge, _FRIEND) == []
    assert await _search(knowledge, _MEMBER) == ["f"]
    assert "f" not in knowledge.store.sets[f"user:kb:shared:{_FRIEND_ID}"]
    assert "f" in knowledge.store.sets[f"group:kb:facts:{_TEAM}"]


@pytest.mark.asyncio
async def test_a_person_share_of_a_private_fact_does_not_bring_back_an_old_team(knowledge, teams):
    _leave_lists(knowledge, "f", "private", group_ids=[_TEAM])

    answer = await _share("f", user_ids=[_FRIEND_ID])

    assert (answer["shared_with"], answer["group_ids"]) == ([_FRIEND_ID], [])
    assert await _search(knowledge, _MEMBER) == []
    assert await _search(knowledge, _FRIEND) == ["f"]
    assert "f" not in knowledge.store.sets[f"group:kb:facts:{_TEAM}"]
    assert "f" in knowledge.store.sets[f"user:kb:shared:{_FRIEND_ID}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("visibility", ["organization", "system", "public"])
async def test_a_share_of_a_wider_fact_keeps_no_list_that_was_not_in_force(knowledge, teams, visibility):
    _leave_lists(knowledge, "f", visibility, shared_with=[_OUTSIDER_ID])

    answer = await _share("f", group_ids=[_TEAM])

    assert (answer["visibility"], answer["shared_with"], answer["group_ids"]) == (visibility, [], [_TEAM])
    assert "f" not in knowledge.store.sets[f"user:kb:shared:{_OUTSIDER_ID}"]


@pytest.mark.asyncio
async def test_a_group_fact_reaches_its_teams_and_not_a_listed_person(knowledge, teams):
    _leave_lists(knowledge, "f", "group", group_ids=[_TEAM], shared_with=[_FRIEND_ID])

    assert await _search(knowledge, _MEMBER) == ["f"]
    assert await _search(knowledge, _FRIEND) == []
    assert private_to_nobody([knowledge.hit("f")])["total"] == 0


@pytest.mark.asyncio
async def test_naming_a_person_on_a_group_fact_keeps_its_teams_and_no_old_person(knowledge, teams):
    _leave_lists(knowledge, "f", "group", group_ids=[_TEAM], shared_with=[_OUTSIDER_ID])

    answer = await _share("f", user_ids=[_FRIEND_ID])

    assert (answer["visibility"], answer["shared_with"], answer["group_ids"]) == ("shared", [_FRIEND_ID], [_TEAM])
    assert await _search(knowledge, _OUTSIDER) == []


@pytest.mark.asyncio
async def test_the_teams_keep_access_when_the_last_person_leaves(knowledge, teams):
    await _share("f", user_ids=[_FRIEND_ID], group_ids=[_TEAM])

    answer = await collab.unshare_knowledge("f", _FRIEND_ID, MagicMock(), _OWNER, entity_type="user")

    assert (answer["visibility"], answer["shared_with"]) == ("shared", [])
    assert await _search(knowledge, _MEMBER) == ["f"]
    assert await _search(knowledge, _FRIEND) == []


@pytest.mark.parametrize(
    "visibility,lists,nobody",
    [("shared", {"group_ids": [_TEAM]}, 0), ("group", {"shared_with": [_FRIEND_ID]}, 1)],
)
def test_the_count_of_facts_nobody_reads_follows_the_lists_in_force(visibility, lists, nobody):
    assert private_to_nobody([{"metadata": {"visibility": visibility, **lists}}])["total"] == nobody


async def _set_permissions(visibility, group_ids=None, user=_OWNER):
    body = SimpleNamespace(visibility=visibility, organization_id=None, group_ids=group_ids)
    return await collab.update_knowledge_permissions("f", body, MagicMock(), user)


@pytest.mark.asyncio
async def test_shared_to_group_narrows_to_the_teams_and_shared_again_brings_nobody_back(knowledge, teams):
    await _share("f", user_ids=[_FRIEND_ID], group_ids=[_TEAM])

    await _set_permissions("group", [_TEAM])
    assert await _search(knowledge, _FRIEND) == []
    assert await _search(knowledge, _MEMBER) == ["f"]

    await _set_permissions("shared", [_TEAM])
    assert await _search(knowledge, _FRIEND) == []
    assert knowledge.hit("f")["metadata"]["shared_with"] == []


@pytest.mark.asyncio
async def test_the_permissions_route_drops_lists_the_previous_visibility_did_not_hold(knowledge, teams):
    _leave_lists(knowledge, "f", "private", shared_with=[_FRIEND_ID])

    await _set_permissions("shared")

    assert await _search(knowledge, _FRIEND) == []
    assert "f" not in knowledge.store.sets[f"user:kb:shared:{_FRIEND_ID}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("team_id", [_OTHER_ORG_TEAM, _UNKNOWN_TEAM, "not-an-id"])
async def test_a_team_outside_the_organisation_is_answered_as_an_unknown_one(knowledge, teams, team_id):
    before = knowledge.hit("f")
    calls = (_share("f", group_ids=[_TEAM, team_id]), _set_permissions("group", [team_id]))

    for call in calls:
        with pytest.raises(HTTPException) as refused:
            await call
        assert (refused.value.status_code, refused.value.detail) == (404, "Team not found")
    assert knowledge.hit("f") == before


@pytest.mark.asyncio
async def test_an_administrator_without_an_organisation_names_no_team(knowledge, teams):
    admin = {"user_id": _OWNER_ID, "role": "admin"}

    with pytest.raises(HTTPException) as refused:
        await _set_permissions("group", [_TEAM], user=admin)

    assert refused.value.status_code == 404


@pytest.mark.asyncio
async def test_a_failed_lookup_is_never_a_cache_entry_even_after_the_lookup_recovers(knowledge, teams):
    await _share("f", group_ids=[_TEAM])
    hits = [knowledge.hit("f")]
    teams.fails = True
    reader = await resolve_reader(kb_principal(_MEMBER))
    teams.fails = False
    tenant_groups._failed.clear()

    with patch("services.rag_visibility.trusted_acl_epoch", AsyncMock(return_value="e")):
        assert await cache_scope(reader) is None
    assert await filter_for_principal(hits, reader, knowledge.ownership_manager) == []  # the same answer as the key

    teams.remove(_MEMBER_ID)
    assert await filter_for_principal(hits, kb_principal(_MEMBER), knowledge.ownership_manager) == []


@pytest.mark.asyncio
async def test_a_code_search_with_unknown_teams_is_not_cached(teams):
    teams.fails = True

    with patch.object(npu_code_search_reader, "trusted_acl_epoch", AsyncMock(return_value="e")):
        _reader, key = await npu_code_search_reader.cache_reader("semantic", kb_principal(_MEMBER))

    assert key is None


@pytest.mark.asyncio
async def test_a_failed_lookup_is_remembered_for_a_moment(knowledge, teams):
    teams.fails = True

    assert await tenant_groups.team_ids_of(_MEMBER_ID, _ORG) is None
    assert await tenant_groups.team_ids_of(_MEMBER_ID, _ORG) is None

    assert teams.asked == [_MEMBER_ID]


async def _never(*_args):
    await asyncio.Event().wait()


@asynccontextmanager
async def _no_session_ever():
    await _never()
    yield


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target,stalled",
    [
        ("knowledge.tenant_groups._lookup_team_ids", _never),
        ("knowledge.tenant_groups.read_membership_epoch", _never),
        ("user_management.database.db_session_context", _no_session_ever),
    ],
    ids=["query", "epoch", "session"],
)
async def test_a_lookup_that_stalls_at_any_step_counts_as_failed(teams, target, stalled):
    with patch(target, stalled), patch.object(tenant_groups, "KB_TENANT_GROUPS_TIMEOUT_SECONDS", 0.01):
        assert await tenant_groups.team_ids_of(_MEMBER_ID, _ORG) is None


@pytest.mark.asyncio
async def test_a_failed_tenant_lookup_is_not_asked_again_for_the_same_read(knowledge, teams):
    await _share("f", group_ids=[_TEAM])
    teams.asked.clear()
    teams.fails = True
    tenant = SimpleNamespace(user_id=_MEMBER_ID, org_id=_ORG)
    principal = await kb_principal_from_tenant(tenant, MagicMock())
    teams.fails = False
    tenant_groups._failed.clear()

    assert tenant_groups.teams_unknown(principal)
    assert await filter_for_principal([knowledge.hit("f")], principal, knowledge.ownership_manager) == []
    assert teams.asked == [_MEMBER_ID]


def _list_by_scope():
    return _by_scope(_MEMBER)


def _list_of_group():
    return _group_list(_MEMBER)


def _list_of_organization():
    return collab.get_organization_knowledge(_ORG, MagicMock(), _MEMBER, _pages())


@pytest.mark.asyncio
@pytest.mark.parametrize("listing", [_list_by_scope, _list_of_group, _list_of_organization])
async def test_a_list_route_looks_the_teams_up_once(knowledge, teams, listing):
    await _share("f", group_ids=[_TEAM])
    lookup = AsyncMock(wraps=tenant_groups.team_ids_of)

    with patch.object(tenant_groups, "team_ids_of", lookup):
        await listing()

    assert lookup.await_count == 1


@pytest.mark.asyncio
async def test_the_advanced_search_route_looks_the_teams_up_once(knowledge, teams):
    service = MagicMock(advanced_search=AsyncMock(return_value=([], MagicMock())))
    body = SimpleNamespace(query="q", max_results=5, enable_reranking=False, timeout=None, return_context=False)
    lookup = AsyncMock(wraps=tenant_groups.team_ids_of)

    with (
        patch.object(tenant_groups, "team_ids_of", lookup),
        patch.object(knowledge_rag, "_build_search_metrics", return_value={}),
    ):
        await knowledge_rag.advanced_search(body, service, _MEMBER)

    assert lookup.await_count == 1
    assert service.advanced_search.await_args.kwargs["principal"].group_ids == {_TEAM}


@pytest.mark.asyncio
@pytest.mark.parametrize("spelling", [_TEAM.replace("-", ""), "{" + _TEAM + "}"], ids=["no-hyphens", "braces"])
async def test_a_team_is_removed_however_its_id_is_spelled(knowledge, teams, spelling):
    await _share("f", group_ids=[_TEAM])

    answer = await collab.unshare_knowledge("f", spelling, MagicMock(), _OWNER, entity_type="group")

    assert (answer["visibility"], answer["group_ids"]) == ("private", [])
    assert await _search(knowledge, _MEMBER) == []
    assert "f" not in knowledge.store.sets[f"group:kb:facts:{_TEAM}"]


@pytest.mark.asyncio
async def test_a_stored_team_id_of_another_spelling_is_removed_by_the_usual_one(knowledge, teams):
    stored = _TEAM.replace("-", "")
    _leave_lists(knowledge, "f", "group", group_ids=[stored])

    answer = await collab.unshare_knowledge("f", _TEAM, MagicMock(), _OWNER, entity_type="group")

    assert answer["group_ids"] == []
    assert "f" not in knowledge.store.sets[f"group:kb:facts:{stored}"]


@pytest.mark.parametrize(
    ("before", "people", "teams"),
    [("private", [], []), ("organization", [], []), ("group", [], [_TEAM]), ("shared", [_FRIEND_ID], [_TEAM])],
)
def test_a_new_visibility_alone_brings_back_no_earlier_share(before, people, teams):
    stored = {"visibility": before, "shared_with": [_FRIEND_ID], "group_ids": [_TEAM]}

    merge_update_metadata(stored, {"visibility": "group" if before == "shared" else "shared"})

    assert (stored["shared_with"], stored["group_ids"]) == (people, teams)


def test_shares_named_with_a_new_visibility_are_stored():
    stored = {"visibility": "private", "shared_with": [_FRIEND_ID], "group_ids": []}

    merge_update_metadata(stored, {"visibility": "shared", "shared_with": [_MEMBER_ID], "title": "t"})

    assert stored["shared_with"] == [_MEMBER_ID]
