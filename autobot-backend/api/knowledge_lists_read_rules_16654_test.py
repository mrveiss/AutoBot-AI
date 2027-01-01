# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The knowledge lists by scope, organization and group follow the read rule the search follows (#16654).

The real ``KnowledgeOwnership`` files and checks the facts, over an in-memory store.
"""

from __future__ import annotations

import json
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio

from api import knowledge_collaboration as collab
from api import knowledge_readable_ids
from knowledge import ownership, search_filters
from knowledge.ownership import KnowledgeOwnership

_ORG = "org-1"
_ANNA = {"user_id": "anna", "org_id": _ORG, "role": "user"}
_BEN = {"user_id": "ben", "org_id": _ORG, "role": "user"}


class _Store:
    """The Redis commands the ownership manager uses, and the two reads the routes await."""

    def __init__(self):
        self.sets = defaultdict(set)
        self.hashes = {}
        self.round_trips = []

    def sadd(self, key, *members):
        self.sets[key].update(members)

    def set(self, key, value, nx=False):
        return True

    def smembers(self, key):
        return {member.encode() for member in self.sets[key]}

    def pipeline(self, transaction=True):
        asked = []

        def execute():
            self.round_trips.append(len(asked))
            return [self.hashes.get(key, {}).get(field) for key, field in asked]

        return SimpleNamespace(hget=lambda key, field: asked.append((key, field)), execute=execute)

    async def hgetall(self, key):
        return self.hashes.get(key, {})


class _Knowledge:
    def __init__(self):
        self.store = _Store()
        self.ownership_manager = KnowledgeOwnership(self.store)

    def redis(self):
        return self.store

    async def file_fact(self, fact_id, owner_id, visibility, **metadata):
        await self.ownership_manager.set_owner(fact_id, owner_id, visibility=visibility, **metadata)
        self.write(fact_id, json.dumps({"owner_id": owner_id, "visibility": visibility, **metadata}))

    def write(self, fact_id, raw):
        self.store.hashes[f"fact:{fact_id}"] = {"content": f"text of {fact_id}", "metadata": raw}


@pytest_asyncio.fixture
async def knowledge():
    kb = _Knowledge()
    await kb.file_fact("a-private", "anna", "private", organization_id=_ORG)
    await kb.file_fact("b-private", "ben", "private", organization_id=_ORG)
    await kb.file_fact("c-org", "anna", "organization", organization_id=_ORG)
    await kb.file_fact("d-shared", "anna", "shared", organization_id=_ORG, shared_with=["ben"])
    await kb.file_fact("e-system", "anna", "system")
    with patch.object(collab, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        yield kb


def _pages(limit=50, offset=0):
    return SimpleNamespace(limit=limit, offset=offset)


async def _organization(user, **pages):
    return await collab.get_organization_knowledge(_ORG, MagicMock(), user, _pages(**pages))


async def _by_scope(user, scope=None, **pages):
    return await collab.get_knowledge_by_scope(MagicMock(), user, scope, _pages(**pages))


def _ids(answer):
    return [fact["id"] for fact in answer["facts"]]


@pytest.mark.asyncio
async def test_the_organization_list_holds_what_the_member_may_read(knowledge):
    answer = await _organization(_BEN)
    assert _ids(answer) == ["b-private", "c-org", "d-shared"]
    assert answer["count"] == 3
    assert "a-private" not in str(answer)
    assert _ids(await _organization(_ANNA)) == ["a-private", "c-org", "d-shared"]


@pytest.mark.asyncio
async def test_the_list_by_scope_holds_and_counts_what_the_member_may_read(knowledge):
    answer = await _by_scope(_BEN)
    assert _ids(answer) == ["b-private", "c-org", "d-shared", "e-system"]
    assert (answer["count"], answer["total"]) == (4, 4)
    private = await _by_scope(_BEN, "private")
    assert (_ids(private), private["total"]) == (["b-private"], 1)


@pytest.mark.asyncio
async def test_a_page_is_cut_after_the_check(knowledge):
    assert _ids(await _organization(_BEN, limit=1)) == ["b-private"]
    assert _ids(await _organization(_BEN, limit=2, offset=1)) == ["c-org", "d-shared"]
    second = await _by_scope(_BEN, limit=2, offset=2)
    assert (_ids(second), second["count"], second["total"]) == (["d-shared", "e-system"], 2, 4)


@pytest.mark.asyncio
async def test_an_admin_of_the_organization_still_sees_every_fact_filed_under_it(knowledge):
    admin = {"user_id": "root", "org_id": _ORG, "role": "admin"}
    everything = ["a-private", "b-private", "c-org", "d-shared"]
    assert _ids(await _organization(admin)) == everything
    assert _ids(await _by_scope(admin)) == [*everything, "e-system"]
    assert _ids(await _by_scope(admin, "private")) == ["a-private", "b-private"]


@pytest.mark.asyncio
async def test_a_group_list_decides_on_the_stored_record_not_on_the_index(knowledge):
    await knowledge.file_fact("g-group", "anna", "group", group_ids=["team-1"])
    await knowledge.file_fact("h-left", "anna", "group", group_ids=["team-1"])
    knowledge.write("h-left", json.dumps({"owner_id": "anna", "visibility": "private"}))  # its index entry stayed
    context, member = "request_user_context", ("ben", _ORG, ["team-1"])
    with (
        patch.object(collab, context, AsyncMock(return_value=member)),
        patch.object(knowledge_readable_ids, context, AsyncMock(return_value=member)),
        patch.object(search_filters, context, AsyncMock(return_value=member)),
    ):
        answer = await collab.get_group_knowledge("team-1", MagicMock(), _BEN, _pages())
    assert (_ids(answer), answer["count"]) == (["g-group"], 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["{not json", pytest.param("9" * 5000, id="huge-number"), "[]", "null", '"text"', "{}"])
async def test_a_fact_whose_metadata_cannot_be_read_is_left_out_and_the_rest_is_listed(knowledge, raw):
    knowledge.write("c-org", raw)
    assert _ids(await _organization(_BEN)) == ["b-private", "d-shared"]


@pytest.mark.asyncio
async def test_an_index_entry_without_a_record_is_left_out(knowledge):
    del knowledge.store.hashes["fact:c-org"]
    assert _ids(await _organization(_BEN)) == ["b-private", "d-shared"]


@pytest.mark.asyncio
async def test_an_admins_total_counts_only_facts_that_have_a_record(knowledge):
    del knowledge.store.hashes["fact:c-org"]
    admin = {"user_id": "root", "org_id": _ORG, "role": "admin"}
    answer = await _by_scope(admin)
    assert (_ids(answer), answer["total"]) == (["a-private", "b-private", "d-shared", "e-system"], 4)
    assert _ids(await _organization(admin, limit=2, offset=1)) == ["b-private", "d-shared"]


@pytest.mark.asyncio
async def test_a_page_of_one_scope_is_cut_after_both_filters(knowledge):
    await knowledge.file_fact("f-org", "ben", "organization", organization_id=_ORG)
    first = await _by_scope(_BEN, "organization", limit=1)
    assert (_ids(first), first["count"], first["total"]) == (["c-org"], 1, 2)
    assert _ids(await _by_scope(_BEN, "organization", limit=1, offset=1)) == ["f-org"]


@pytest.mark.asyncio
async def test_a_fact_made_private_after_the_list_was_built_is_not_returned(knowledge):
    listed = knowledge.ownership_manager.filter_accessible_facts

    async def then_made_private(*args):
        fact_ids = await listed(*args)
        knowledge.write("c-org", json.dumps({"owner_id": "anna", "visibility": "private"}))
        return fact_ids

    with patch.object(knowledge.ownership_manager, "filter_accessible_facts", then_made_private):
        answer = await _organization(_BEN)
    assert (_ids(answer), answer["count"]) == (["b-private", "d-shared"], 2)


@pytest.mark.asyncio
async def test_a_large_organization_is_read_in_batches(knowledge, monkeypatch):
    monkeypatch.setattr(ownership, "_METADATA_BATCH", 3)
    assert _ids(await _organization(_BEN)) == ["b-private", "c-org", "d-shared"]
    assert knowledge.store.round_trips == [3, 1]
