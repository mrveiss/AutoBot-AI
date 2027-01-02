# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Two changes of one entry at the same time do not undo each other (#24316).

The routes, ``KnowledgeOwnership`` and ``work_claims`` are the real ones; Redis is fakeredis. The store
stand-in merges and re-files as ``update_fact`` does.
"""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import fakeredis
import pytest
from fastapi import HTTPException

from api import knowledge_collaboration as collab
from api.chat_knowledge_session_facts import _preserve_single_fact
from api.knowledge_maintenance import _handle_update_fact_result
from autobot_shared.content_digest import content_digest
from autobot_shared.coordination import work_claims
from autobot_shared.ssot_config import config
from knowledge import fact_claim as fact_claim_module
from knowledge.fact_claim import BUSY, UNAVAILABLE, FactClaimUnavailable, fact_refusal
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.fact_sharing import FactSharingMixin
from knowledge.ingest_sanitize import merge_update_metadata
from knowledge.ownership import KnowledgeOwnership
from knowledge.ownership_index import index_ownership, reindex_ownership
from knowledge.tags import TagsMixin
from knowledge.versioning import VersioningMixin
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse
from tests.helpers._storing_kb import StoringFakeKB

_OWNER = {"user_id": "owner", "role": "user"}
_STRANGER = {"user_id": "stranger", "role": "user"}


class _Store:
    """The entry's record and its indexes, in one fake Redis."""

    def __init__(self, **metadata):
        self.redis_client = fakeredis.FakeRedis(decode_responses=True)
        self.ownership_manager = KnowledgeOwnership(self.redis_client)
        self._put({"owner_id": "owner", "visibility": "shared", **metadata})
        self.writes = 0

    def _put(self, metadata):
        self.redis_client.hset("fact:f1", mapping={"content": "text", "metadata": json.dumps(metadata)})

    def metadata(self):
        return json.loads(self.redis_client.hget("fact:f1", "metadata"))

    def get_fact(self, fact_id):
        return {"fact_id": fact_id, "content": "text", "metadata": self.metadata()}

    async def update_fact(self, fact_id, metadata):
        old = self.metadata()
        merged = dict(old)
        merge_update_metadata(merged, metadata)
        await reindex_ownership(self.ownership_manager, fact_id, old, merged)
        self._put(merged)
        self.writes += 1
        return {"status": "success"}

    def readers(self):
        return {name for name in ("ann", "bob", "carol") if self.redis_client.smembers(f"user:kb:shared:{name}")}


async def _filed(**metadata) -> _Store:
    kb = _Store(**metadata)
    await index_ownership(kb.ownership_manager, "f1", kb.metadata())
    return kb


async def _share(kb, user=_OWNER, **named):
    body = SimpleNamespace(user_ids=named.get("user_ids"), group_ids=None)
    with patch.object(collab, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        return await collab.share_knowledge("f1", body, MagicMock(), user)


async def _unshare(kb, name):
    with patch.object(collab, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        return await collab.unshare_knowledge("f1", name, MagicMock(), _OWNER, entity_type="user")


def _held_by_another():
    return work_claims.work_claim(f"kb:shares/{content_digest('f1')}", agent_id="another-writer", intent="test")


@pytest.mark.asyncio
async def test_a_second_writer_is_refused_while_the_first_holds_the_entry():
    kb = await _filed(shared_with=["ann", "bob"])
    inside, go_on = asyncio.Event(), asyncio.Event()
    write = kb.update_fact

    async def slow_write(fact_id, metadata):
        inside.set()
        await go_on.wait()
        return await write(fact_id, metadata)

    kb.update_fact = slow_write
    removal = asyncio.create_task(_unshare(kb, "bob"))
    await inside.wait()

    with pytest.raises(HTTPException) as refused:
        await _share(kb, user_ids=["carol"])
    assert refused.value.status_code == 409
    assert refused.value.detail["message"] == BUSY
    assert sorted(refused.value.detail["shared_with"]) == ["ann", "bob"]  # what is stored at this moment
    direct = _editing_kb({})  # the real update_fact, not this store's stand-in
    assert (await direct.update_fact("f1", metadata={"title": "t"})).get("busy") is True
    direct._durable_update_or_adopt.assert_not_awaited()

    go_on.set()
    await removal
    kb.update_fact = write
    await _share(kb, user_ids=["carol"])

    assert sorted(kb.metadata()["shared_with"]) == ["ann", "carol"]
    assert kb.readers() == {"ann", "carol"}


@pytest.mark.asyncio
async def test_a_caller_without_the_right_to_write_takes_no_claim():
    kb = await _filed(shared_with=["ann"])

    async with _held_by_another():
        with pytest.raises(HTTPException) as refused:
            await _share(kb, user=_STRANGER, user_ids=["stranger"])

    assert refused.value.status_code == 404  # permission is checked before the claim
    assert kb.writes == 0


@pytest.mark.asyncio
async def test_without_the_claim_store_nothing_is_written(monkeypatch):
    kb = await _filed(shared_with=["ann"])
    monkeypatch.setattr(work_claims, "get_async_redis_client", AsyncMock(return_value=None))

    with pytest.raises(HTTPException) as refused:
        await _share(kb, user_ids=["carol"])

    assert (refused.value.status_code, refused.value.detail) == (503, UNAVAILABLE)
    assert kb.writes == 0 and kb.metadata()["shared_with"] == ["ann"]
    assert kb.readers() == {"ann"}


@pytest.mark.asyncio
async def test_a_failed_write_releases_the_claim():
    kb = await _filed(shared_with=["ann"])
    kb.update_fact = AsyncMock(return_value={"status": "error", "message": "x"})

    with pytest.raises(HTTPException) as failed:
        await _share(kb, user_ids=["carol"])

    assert failed.value.status_code == 500
    assert await work_claims.list_claims("kb") == []


def _editing_kb(stored: dict) -> StoringFakeKB:
    kb = StoringFakeKB()
    kb.ownership_manager = None  # its indexes are not the question here
    kb._read_fact_for_write = AsyncMock(return_value=({"content": "old"}, stored))
    kb._refresh_content_hash = AsyncMock()
    kb._durable_update_or_adopt = AsyncMock(return_value=True)
    return kb


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored,change",
    [
        ({"shared_with": ["ann"]}, {"title": "t"}),
        ({}, {"visibility": "private"}),
        ({}, {"title": "t"}),  # every write is claimed, whatever the entry holds
    ],
)
async def test_update_fact_writes_nothing_while_another_writer_holds_the_entry(stored, change):
    kb = _editing_kb(dict(stored))

    async with _held_by_another():
        answer = await kb.update_fact("f1", content="new", metadata=change)

    assert (answer["status"], answer["busy"]) == ("error", True)
    kb._durable_update_or_adopt.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_fact_holds_the_claim_while_it_writes():
    kb = _editing_kb({})
    held = []

    async def durable_write(*_args, **_kwargs):
        held.extend(await work_claims.list_claims("kb"))
        return True

    kb._durable_update_or_adopt = durable_write

    await kb.update_fact("f1", metadata={"title": "t"})

    assert len(held) == 1
    assert await work_claims.list_claims("kb") == []


@pytest.mark.asyncio
async def test_a_tag_change_is_refused_while_another_writer_holds_the_entry():
    kb = await _filed(shared_with=["ann"], tags=["a"])
    before = kb.metadata()

    async with _held_by_another():
        answer = await _Tagged(kb.redis_client).add_tags_to_fact("f1", ["b"])

    assert (answer["status"], answer["busy"], answer["message"]) == ("error", True, BUSY)
    assert kb.metadata() == before


@pytest.mark.asyncio
async def test_a_claim_store_that_fails_at_the_write_answers_unavailable():
    kb = await _filed(shared_with=["ann"])
    kb.update_fact = AsyncMock(return_value=fact_refusal(FactClaimUnavailable()))

    with pytest.raises(HTTPException) as refused:
        await _share(kb, user_ids=["carol"])

    assert (refused.value.status_code, refused.value.detail) == (503, UNAVAILABLE)


def _save_to_hash(redis_client, fact_id, content, metadata):
    """What ``update_fact`` leaves in Redis: the named fields merged, the text replaced when one is given."""
    stored = json.loads(redis_client.hget(f"fact:{fact_id}", "metadata") or "{}")
    merge_update_metadata(stored, metadata)
    written = {"metadata": json.dumps(stored), **({} if content is None else {"content": content})}
    redis_client.hset(f"fact:{fact_id}", mapping=written)
    return {"status": "success"}


class _Versioned(VersioningMixin):
    def __init__(self, redis_client):
        self.redis_client = redis_client

    async def update_fact(self, fact_id, content=None, metadata=None, touch=True):
        return _save_to_hash(self.redis_client, fact_id, content, metadata)


@pytest.mark.asyncio
async def test_a_revert_restores_text_not_permissions():
    kb = await _filed(shared_with=["ann"])
    old = {"content": "older", "metadata": {"visibility": "shared", "shared_with": ["ann", "bob"], "title": "old"}}

    assert await _Versioned(kb.redis_client)._apply_version_to_fact("f1", old) is True

    assert kb.metadata()["shared_with"] == ["ann"]
    assert (kb.metadata()["title"], kb.metadata()["owner_id"]) == ("old", "owner")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,value",
    [
        ("collection", config.research_quarantine_collection),
        ("verification_status", "rejected"),
        ("superseded_pending", "True"),
        ("is_active", "False"),
        ("valid_from", "2999-01-01T00:00:00+00:00"),
        ("valid_to", "2000-01-01T00:00:00+00:00"),
        ("valid_until", "2000-01-01T00:00:00+00:00"),
    ],
)
async def test_a_revert_keeps_the_entrys_current_state_marks(field, value):
    marked, unmarked = await _filed(**{field: value}), await _filed()
    versioned_without = {"content": "older", "metadata": {"title": "old"}}
    versioned_with = {"content": "older", "metadata": {field: value}}

    assert await _Versioned(marked.redis_client)._apply_version_to_fact("f1", versioned_without) is True
    assert await _Versioned(unmarked.redis_client)._apply_version_to_fact("f1", versioned_with) is True

    assert marked.metadata()[field] == value
    assert field not in unmarked.metadata()


@pytest.mark.asyncio
async def test_preserving_a_session_fact_writes_only_its_flags():
    """A write changes only the fields it names."""
    kb = MagicMock(update_fact=AsyncMock(return_value={"status": "success"}))
    kb.get_fact = MagicMock(return_value={"metadata": {"shared_with": ["bob"], "title": "t"}})
    kb.get_session_for_fact = AsyncMock(return_value="s1")

    await _preserve_single_fact(kb, "f1", "s1", True, "now", asyncio.Semaphore(1))

    written = kb.update_fact.await_args.kwargs["metadata"]
    assert set(written) == {"important", "preserve", "preserved_at", "preserved_from_deletion"}


class _SessionSharing(FactSharingMixin):
    def __init__(self, store):
        self.redis_client, self.ownership_manager = store.redis_client, store.ownership_manager
        self.update_fact = AsyncMock(return_value={"status": "success"})


@pytest.mark.asyncio
async def test_sharing_a_chats_facts_refuses_one_another_writer_holds():
    kb = _SessionSharing(await _filed(shared_with=["ann"]))

    async with _held_by_another():
        answer = await kb.share_facts(["f1"], ["carol"], "owner", _OWNER)

    assert answer == {"shared_count": 0, "errors": [{"fact_id": "f1", "error": BUSY}]}
    kb.update_fact.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_share_saved_while_search_is_behind_counts_and_warns():
    kb = _SessionSharing(await _filed())
    kb.update_fact.return_value = {"status": "error", "message": "saved, search is behind", "search_stale": True}

    answer = await kb.share_facts(["f1"], ["carol"], "owner", _OWNER)

    assert (answer["shared_count"], answer["errors"]) == (1, [])
    assert answer["warnings"] == [{"fact_id": "f1", "warning": "saved, search is behind"}]


@pytest.mark.asyncio
async def test_a_refused_revert_says_why():
    kb = _Versioned((await _filed()).redis_client)
    target = {"content": "older", "metadata": {}}
    kb.get_version = AsyncMock(return_value={"status": "success", "version": target})

    async with _held_by_another():
        answer = await kb.revert_to_version("f1", 1)

    assert (answer["status"], answer["busy"], answer["message"]) == ("error", True, BUSY)


class _Tagged(TagsMixin):
    def __init__(self, redis_client):
        self.redis_client = redis_client

    async def update_fact(self, fact_id, content=None, metadata=None, touch=True):
        return _save_to_hash(self.redis_client, fact_id, content, metadata)


@pytest.mark.asyncio
async def test_a_tag_rename_keeps_a_held_entry_under_the_old_tag():
    redis = fakeredis.FakeRedis(decode_responses=True)
    for fact_id in ("f1", "f2"):
        redis.hset(f"fact:{fact_id}", "metadata", json.dumps({"tags": ["old"]}))
        redis.sadd("tag:old", fact_id)

    async with _held_by_another():  # holds f1
        answer = await _Tagged(redis).rename_tag("old", "new")

    assert (answer["status"], answer["affected_count"], answer["not_changed_count"]) == ("partial_success", 1, 1)
    assert answer["message"] == f"1 facts updated, 1 not changed: {BUSY}"
    assert (redis.smembers("tag:old"), redis.smembers("tag:new")) == ({"f1"}, {"f2"})
    assert json.loads(redis.hget("fact:f1", "metadata"))["tags"] == ["old"]


@pytest.mark.parametrize("flag,status", [("busy", 409), ("unavailable", 503)])
def test_the_edit_route_answers_a_refused_write_by_its_reason(flag, status):
    with pytest.raises(HTTPException) as refused:
        _handle_update_fact_result({"status": "error", "message": "fixed", flag: True}, "f1")

    assert refused.value.status_code == status


def _tagged_entries(**tags_by_id):
    """Entries with their metadata tags; every one of them is filed under ``tag:old``."""
    redis = fakeredis.FakeRedis(decode_responses=True)
    for fact_id, tags in tags_by_id.items():
        redis.hset(f"fact:{fact_id}", "metadata", json.dumps({"tags": tags}))
        redis.sadd("tag:old", fact_id)
    return redis


def _stored_tags(redis, fact_id):
    return json.loads(redis.hget(f"fact:{fact_id}", "metadata"))["tags"]


def _rename(kb):
    return kb.rename_tag("old", "new")


def _merge(kb):
    return kb.merge_tags(["old"], "new")


def _delete(kb):
    return kb.delete_tag_globally("old")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [_rename, _merge, _delete])
async def test_an_entry_tagged_during_the_change_stays_under_the_tag(change):
    redis = _tagged_entries(f1=["old"])
    kb = _Tagged(redis)
    members = redis.smembers

    def members_then_a_new_one(key):
        found = members(key)
        redis.sadd("tag:old", "f9")
        return found

    with patch.object(redis, "smembers", members_then_a_new_one):
        await change(kb)

    assert members("tag:old") == {"f9"}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [_rename, _merge])
async def test_an_entry_that_no_longer_has_the_tag_gets_no_new_one(change):
    redis = _tagged_entries(f1=["other"])

    answer = await change(_Tagged(redis))

    assert (answer["affected_count"], answer.get("status"), answer.get("not_changed_count")) == (0, None, None)
    assert _stored_tags(redis, "f1") == ["other"]
    assert (redis.smembers("tag:old"), redis.smembers("tag:new")) == (set(), set())


@pytest.mark.asyncio
@pytest.mark.parametrize("command,first", [("sadd", "add_tags_to_fact"), ("srem", "remove_tags_from_fact")])
async def test_the_tag_sets_change_inside_the_claim(command, first):
    redis = _tagged_entries(f1=["old"])
    kb = _Tagged(redis)
    inside, go_on = threading.Event(), threading.Event()
    real = getattr(redis, command)

    def held_open(*args):
        inside.set()
        go_on.wait(5)
        return real(*args)

    with patch.object(redis, command, held_open):
        running = asyncio.create_task(getattr(kb, first)("f1", ["old"]))
        assert await asyncio.to_thread(inside.wait, 5)
        second = await (kb.remove_tags_from_fact if first == "add_tags_to_fact" else kb.add_tags_to_fact)("f1", ["old"])
        go_on.set()
        await running

    assert second.get("busy") is True


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["add_tags_to_fact", "remove_tags_from_fact"])
async def test_an_entry_deleted_before_the_claim_is_not_written_back(change):
    redis = _tagged_entries(f1=["old"])
    take = fact_claim_module.work_claim

    def deleted_first(*args, **kwargs):
        redis.delete("fact:f1")
        return take(*args, **kwargs)

    with patch.object(fact_claim_module, "work_claim", deleted_first):
        answer = await getattr(_Tagged(redis), change)("f1", ["new"])

    assert (answer["status"], answer["message"]) == ("error", FACT_NOT_FOUND)
    assert redis.exists("fact:f1") == 0


@pytest.mark.asyncio
async def test_an_entry_without_metadata_can_be_tagged():
    redis = fakeredis.FakeRedis(decode_responses=True)
    redis.hset("fact:f1", "content", "text")

    answer = await _Tagged(redis).add_tags_to_fact("f1", ["new"])

    assert (answer["status"], answer["tags"]) == ("success", ["new"])


@pytest.mark.asyncio
async def test_a_revert_works_on_an_entry_that_exists():
    redis = _tagged_entries(f1=["old"])
    take = fact_claim_module.work_claim

    def deleted_first(*args, **kwargs):
        redis.delete("fact:f1")
        return take(*args, **kwargs)

    with patch.object(fact_claim_module, "work_claim", deleted_first):
        written = await _Versioned(redis)._apply_version_to_fact("f1", {"content": "older", "metadata": {}})

    assert written is False
    assert redis.exists("fact:f1") == 0


@pytest.mark.asyncio
async def test_a_repeated_rename_files_an_entry_already_renamed():
    redis = _tagged_entries(f1=["old"])

    with patch.object(redis, "sadd", side_effect=ConnectionError("down")):
        failed = await _Tagged(redis).rename_tag("old", "new")
    again = await _Tagged(redis).rename_tag("old", "new")

    assert (failed["success"], again["success"]) == (False, True)
    assert (redis.smembers("tag:old"), redis.smembers("tag:new")) == (set(), {"f1"})


@pytest.mark.asyncio
async def test_a_cancelled_write_keeps_the_claim_until_it_has_ended():
    redis = _tagged_entries(f1=["old"])
    inside, go_on = threading.Event(), threading.Event()
    real = redis.sadd

    def held_open(*args):
        inside.set()
        go_on.wait(5)
        return real(*args)

    with patch.object(redis, "sadd", held_open):
        running = asyncio.create_task(_Tagged(redis).add_tags_to_fact("f1", ["new"]))
        assert await asyncio.to_thread(inside.wait, 5)
        running.cancel()
        await asyncio.sleep(0.05)
        second = await _Tagged(redis).remove_tags_from_fact("f1", ["old"])
        go_on.set()
        with pytest.raises(asyncio.CancelledError):
            await running

    assert second.get("busy") is True
    assert (redis.smembers("tag:new"), _stored_tags(redis, "f1")) == ({"f1"}, ["new", "old"])


@pytest.mark.asyncio
async def test_a_claim_refused_at_the_write_is_answered_as_a_refusal():
    redis = _tagged_entries(f1=["old"], f2=["old"])
    kb = _Tagged(redis)
    kb.update_fact = AsyncMock(return_value=fact_refusal(FactClaimUnavailable()))

    tagged = await kb.add_tags_to_fact("f1", ["new"])
    renamed = await kb.rename_tag("old", "new")

    assert (tagged["unavailable"], tagged["message"]) == (True, UNAVAILABLE)
    assert (renamed["unavailable"], renamed["not_changed_count"]) == (True, 2)
    assert (redis.smembers("tag:old"), redis.smembers("tag:new")) == ({"f1", "f2"}, set())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "version,old,new",
    [({"tags": ["new"]}, set(), {"f1"}), ({"tags": []}, set(), set()), ({}, {"f1"}, set())],
    ids=["other-tags", "no-tags-then", "tags-not-recorded"],
)
async def test_a_revert_files_the_entry_under_the_tags_it_then_has(version, old, new):
    redis = _tagged_entries(f1=["old"])

    await _Versioned(redis)._apply_version_to_fact("f1", {"content": "older", "metadata": version})

    assert (redis.smembers("tag:old"), redis.smembers("tag:new")) == (old, new)
