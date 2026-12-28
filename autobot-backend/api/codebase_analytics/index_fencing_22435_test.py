# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Lease fencing: a run that lost its source claim writes nothing more (#22435)."""

import asyncio
import contextvars
import logging
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api.codebase_analytics import chromadb_storage, file_analyzer, index_dedup, index_fence, problem_storage, scanner
from api.codebase_analytics.endpoints import indexing
from api.codebase_analytics.index_fence import (
    IndexLeaseLost,
    bind_run,
    ensure_lease,
    fenced_delete,
    fenced_set,
    fenced_write,
)
from api.codebase_analytics.index_graph_claim_22435_test import _real_redis
from api.source_scope import analysis_scope
from autobot_shared.eventually import eventually
from autobot_shared.redis_utils import decode_redis_value
from constants.path_constants import PATH
from tests.fixtures.paged_collection import PagedCollection

KEY = "source:src-1"


class FakeRedis:
    """The claim (``holder``) and the task that claimed the source last (``last``) of one source."""

    def __init__(self, holder, last):
        self.holder, self.last = holder, last

    async def get(self, name):
        return self.last if name.startswith(index_dedup._LAST_PREFIX) else self.holder

    async def eval(self, script, numkeys, *args):
        """The guarded in-flight mark: refused (None) once another task owns the claim, like ``OWNER_GUARD_LUA``."""
        if script.startswith(index_dedup.OWNER_GUARD_LUA):
            owner, holder, last = args[numkeys], decode_redis_value(self.holder), decode_redis_value(self.last)
            return None if holder not in (None, owner) or holder is None and last != owner else 1
        return 1

    async def zrem(self, *_args):
        return 1


def _holder(monkeypatch, holder, last=None):
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=FakeRedis(holder, last)))


@pytest.fixture
def fenced(monkeypatch):
    """A run ("mine") bound to src-1 that holds its claim; flip it with ``_holder(monkeypatch, "newer")``."""
    _holder(monkeypatch, "mine")
    ctx = contextvars.copy_context()
    ctx.run(bind_run, "src-1", None, "mine")
    return ctx


async def _in(ctx, coro_fn, *args, **kwargs):
    """Run an async call inside the run's context, where the fence is bound."""
    return await asyncio.get_running_loop().create_task(coro_fn(*args, **kwargs), context=ctx)


async def test_holds_run_true_for_owner_bytes_and_false_for_an_unowned_source_with_no_last_owner(monkeypatch):
    """An expired last-owner mark is no licence: a paused run cannot tell a later run took the source and left."""
    _holder(monkeypatch, b"mine")
    assert await index_dedup.holds_run(KEY, "mine") is True
    _holder(monkeypatch, None)
    assert await index_dedup.holds_run(KEY, "mine") is False
    assert await index_dedup.run_ownership(KEY, "mine") is False  # a confirmed answer, not an unverifiable one


async def test_holds_run_false_when_another_task_holds_it(monkeypatch):
    _holder(monkeypatch, "newer")
    assert await index_dedup.holds_run(KEY, "mine") is False


async def test_a_lapsed_claim_nobody_took_still_authorises_its_run(monkeypatch):
    _holder(monkeypatch, None, last="mine")
    assert await index_dedup.holds_run(KEY, "mine") is True


async def test_a_claim_taken_over_and_released_no_longer_authorises_the_old_run(monkeypatch):
    """A's claim lapsed, B claimed and finished and released: the empty claim is not A's licence to write (T31)."""
    _holder(monkeypatch, None, last="newer")
    assert await index_dedup.holds_run(KEY, "mine") is False
    assert await index_dedup.holds_run(KEY, "newer") is True  # control: the run that claimed last


async def test_holds_run_fails_closed_with_a_warning_when_redis_is_unavailable(monkeypatch, caplog):
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=None))
    with caplog.at_level(logging.WARNING):
        assert await index_dedup.holds_run(KEY, "mine") is False
    assert KEY in " ".join(r.getMessage() for r in caplog.records)


async def test_a_claim_taken_with_redis_disabled_stays_owned_by_its_process_and_others_fail_closed(monkeypatch):
    """Contrast: a no-Redis claim is process-local ownership, so its run keeps writing and renewing;
    a task that never claimed here still fails closed (#22435)."""
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=None))
    monkeypatch.setattr(index_dedup.config.redis, "enabled", False)  # only a disabled Redis permits a local claim
    monkeypatch.setattr(index_dedup, "_running", {})
    monkeypatch.setattr(index_dedup, "_local_only", {})
    assert await index_dedup.claim_run(KEY, "mine") is None
    assert await index_dedup.holds_run(KEY, "mine") is True
    assert await index_dedup.refresh_run(KEY, "mine") is True
    assert await index_dedup.holds_run(KEY, "other") is False
    await index_dedup.release_run(KEY, "mine")
    assert await index_dedup.holds_run(KEY, "mine") is False


async def test_holds_run_fails_closed_with_a_warning_when_the_claim_cannot_be_read(monkeypatch, caplog):
    broken = MagicMock(get=AsyncMock(side_effect=ConnectionError("boom")))
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=broken))
    with caplog.at_level(logging.WARNING):
        assert await index_dedup.holds_run(KEY, "mine") is False
    assert "boom" in " ".join(r.getMessage() for r in caplog.records)


async def test_a_run_cut_off_from_redis_writes_nothing_more(fenced, monkeypatch):
    collection = MagicMock(upsert=AsyncMock())
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=None))
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._upsert_with_stale_retry, collection, ["a"], ["d"], [{}], None, "mine", 1)
    collection.upsert.assert_not_awaited()


async def test_an_unverifiable_renewal_stops_a_run_cut_off_for_one_beat_short_of_the_claim_ttl(monkeypatch, caplog):
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=None))
    with caplog.at_level(logging.WARNING):
        assert await index_dedup.refresh_run(KEY, "mine") is None  # neither renewed nor superseded
    broken = MagicMock(eval=AsyncMock(side_effect=ConnectionError("boom")))
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=broken))
    with caplog.at_level(logging.WARNING):
        assert await index_dedup.refresh_run(KEY, "mine") is None
    assert "boom" in " ".join(r.getMessage() for r in caplog.records)
    clock = [0.0]
    monkeypatch.setattr(index_dedup, "_now", lambda: clock[0])
    cancel_at = index_dedup.INDEX_CLAIM_TTL_S - index_dedup.KEEPALIVE_INTERVAL_S
    clock[0] = cancel_at - 1
    assert await index_dedup._renewal_outcome(KEY, "mine", 0.0) == (True, 0.0)  # a beat or more before the lapse
    clock[0] = cancel_at
    assert await index_dedup._renewal_outcome(KEY, "mine", 0.0) == (False, 0.0)  # one beat short of it: stops first


async def test_a_contended_acquire_leaves_the_last_owner_untouched_and_a_won_one_records_it(monkeypatch):
    client = await _real_redis()
    key = index_dedup.source_key(f"src-{uuid.uuid4().hex}", None)
    claim, last = index_dedup.owner_keys(key)
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=client))
    try:
        assert await index_dedup._try_set(key, "a") is True
        assert (await client.get(claim), await client.get(last)) == (b"a", b"a") and await client.ttl(last) > 0
        await client.set(last, "b")  # a later owner's mark, written while "c" was paused
        assert await index_dedup._try_set(key, "c") is False
        assert (await client.get(claim), await client.get(last)) == (b"a", b"b")  # the loser wrote nothing
        assert await index_dedup.refresh_run(key, "a") is True  # control: an uncontended renewal is still valid
    finally:
        await client.delete(claim, last, f"{index_dedup._BEAT_PREFIX}a")
        await client.aclose()


async def test_ensure_lease_is_a_noop_without_a_bound_run():
    await ensure_lease()


async def test_a_run_holding_its_claim_writes_normally(fenced):
    collection = MagicMock(upsert=AsyncMock())
    await _in(fenced, chromadb_storage._upsert_with_stale_retry, collection, ["a"], ["d"], [{}], None, "mine", 1)
    collection.upsert.assert_awaited_once()


async def test_a_run_that_lost_its_claim_performs_no_further_write(fenced, monkeypatch):
    collection = MagicMock(upsert=AsyncMock())
    await _in(fenced, chromadb_storage._upsert_with_stale_retry, collection, ["a"], ["d"], [{}], None, "mine", 1)
    _holder(monkeypatch, "newer")
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._upsert_with_stale_retry, collection, ["b"], ["d"], [{}], None, "mine", 2)
    assert collection.upsert.await_count == 1


async def test_the_stale_retry_upsert_is_fenced(fenced, monkeypatch):
    fresh = MagicMock(upsert=AsyncMock())

    async def go_stale(**_):
        _holder(monkeypatch, "newer")  # the takeover lands between the first write and its retry
        raise RuntimeError("collection does not exist")

    stale = MagicMock(upsert=AsyncMock(side_effect=go_stale))
    monkeypatch.setattr(chromadb_storage, "get_code_collection_async", AsyncMock(return_value=fresh))
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._upsert_with_stale_retry, stale, ["a"], ["d"], [{}], None, "mine", 1)
    fresh.upsert.assert_not_awaited()


async def test_a_lost_claim_in_the_parallel_gather_ends_the_run(fenced, monkeypatch):
    _holder(monkeypatch, "newer")
    collection = MagicMock(upsert=AsyncMock())
    monkeypatch.setattr(chromadb_storage, "_record_batch_progress", AsyncMock(return_value=1))
    with pytest.raises(IndexLeaseLost):
        await _in(
            fenced, chromadb_storage._process_batches_parallel,
            collection, ["a", "b"], ["d", "d"], [{}, {}], [0, 1], 1, 2, 2, 2, "mine", None, None, None, None, {},
        )  # fmt: skip
    collection.upsert.assert_not_awaited()


async def test_source_document_deletion_stops_when_the_claim_is_lost(fenced, monkeypatch):
    collection = PagedCollection([("a", {}, ""), ("b", {}, "")], is_async=True, filter_where=False)
    _holder(monkeypatch, "newer")
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._delete_source_documents, collection, "mine", "src-1")
    assert collection.deleted == []


async def test_a_lost_claim_during_collection_recreate_is_raised_not_a_failed_init(fenced, monkeypatch):
    """A lost claim inside _recreate_chromadb_collection ends the run superseded, never as None to retry."""
    collection = PagedCollection([("a", {}, "")], is_async=True, filter_where=False)
    client = MagicMock(get_or_create_collection=AsyncMock(return_value=collection))
    monkeypatch.setattr("knowledge.backends.get_async_default_client", AsyncMock(return_value=client))
    _holder(monkeypatch, "newer")
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._recreate_chromadb_collection, "mine", source_id="src-1")
    assert collection.deleted == []


async def test_hardcodes_are_not_stored_after_losing_the_claim(fenced, monkeypatch):
    _holder(monkeypatch, "newer")
    connect = AsyncMock()
    monkeypatch.setattr(chromadb_storage, "get_redis_connection", connect)
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._store_hardcodes_to_redis, [{"type": "ip"}], "mine", source_id="src-1")
    connect.assert_not_awaited()


async def test_problem_chunk_write_and_its_retry_are_fenced(fenced, monkeypatch):
    collection = MagicMock(upsert=AsyncMock())
    assert await _in(fenced, problem_storage._upsert_problem_chunk, collection, ["a"], ["d"], [{}]) is True
    _holder(monkeypatch, "newer")
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, problem_storage._upsert_problem_chunk, collection, ["b"], ["d"], [{}])
    assert collection.upsert.await_count == 1


async def test_the_problem_chunk_retry_after_a_stale_collection_is_fenced(fenced, monkeypatch):
    fresh = MagicMock(upsert=AsyncMock())
    monkeypatch.setattr(problem_storage, "get_code_collection_async", AsyncMock(return_value=fresh))

    async def go_stale(**_):
        _holder(monkeypatch, "newer")  # the takeover lands between the first write and its retry
        raise RuntimeError("collection does not exist")

    stale = MagicMock(upsert=AsyncMock(side_effect=go_stale))
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, problem_storage._upsert_problem_chunk, stale, ["a"], ["d"], [{}])
    fresh.upsert.assert_not_awaited()


async def test_the_problem_chunk_retry_by_the_owner_reaches_the_fresh_collection(fenced, monkeypatch):
    fresh = MagicMock(upsert=AsyncMock())
    monkeypatch.setattr(problem_storage, "get_code_collection_async", AsyncMock(return_value=fresh))
    stale = MagicMock(upsert=AsyncMock(side_effect=RuntimeError("collection does not exist")))
    assert await _in(fenced, problem_storage._upsert_problem_chunk, stale, ["a"], ["d"], [{}]) is True
    fresh.upsert.assert_awaited_once()


async def test_file_batch_results_re_raise_a_lost_claim():
    with pytest.raises(IndexLeaseLost):
        await file_analyzer._process_batch_results([IndexLeaseLost(KEY)], [Path("a.py")], Path("."), [])


async def test_scan_codebase_does_not_turn_a_lost_claim_into_a_500(monkeypatch):
    monkeypatch.setattr(scanner, "_scan_and_process", AsyncMock(side_effect=IndexLeaseLost(KEY)))
    with pytest.raises(IndexLeaseLost):
        await scanner.scan_codebase(root_path=".", redis_client=MagicMock())
    monkeypatch.setattr(scanner, "_scan_and_process", AsyncMock(side_effect=ValueError("x")))
    with pytest.raises(HTTPException):
        await scanner.scan_codebase(root_path=".", redis_client=MagicMock())


async def test_a_rootless_queued_entry_is_claimed_under_the_key_the_workers_fence_reads(monkeypatch):
    claimed = []

    async def claim(key, task_id):
        claimed.append(key)

    monkeypatch.setattr(indexing, "claim_run", claim)
    monkeypatch.setattr(indexing, "_purge_queued_duplicates", AsyncMock())
    monkeypatch.setattr(indexing, "_launch_job", AsyncMock())
    assert await indexing._start_queued_entry({"source_id": None, "root_path": None}) is True
    scope = analysis_scope(str(PATH.PROJECT_ROOT))  # the scope a fresh POST of this root derives, and the child gets
    worker_key = bind_run(scope, str(PATH.PROJECT_ROOT), "t").key
    assert claimed == [worker_key] == [f"source:{scope}"]


async def test_a_legacy_root_path_entry_launches_the_child_with_the_derived_scope_and_a_registered_one_unchanged(
    monkeypatch,
):
    launched = []
    monkeypatch.setattr(indexing, "claim_run", AsyncMock(return_value=None))
    monkeypatch.setattr(indexing, "_purge_queued_duplicates", AsyncMock())
    monkeypatch.setattr(indexing, "_launch_job", AsyncMock(side_effect=lambda *args: launched.append(args)))
    assert await indexing._start_queued_entry({"source_id": None, "root_path": "/dev/tree"}) is True
    assert await indexing._start_queued_entry({"source_id": "src-1", "root_path": "/clone/src-1"}) is True
    assert [(key, path, source_id) for _, key, path, source_id in launched] == [
        (f"source:{analysis_scope('/dev/tree')}", "/dev/tree", analysis_scope("/dev/tree")),
        ("source:src-1", "/clone/src-1", "src-1"),
    ]


async def test_a_superseded_run_ends_cancelled_not_failed_and_leaves_the_run_record(monkeypatch):
    save, finished = AsyncMock(), AsyncMock()
    monkeypatch.setattr(scanner, "_save_task_to_redis_bound", save)
    monkeypatch.setattr(scanner, "record_run_finished", finished)
    scanner.indexing_tasks["mine"] = {"status": "running"}
    try:
        await scanner._end_superseded("mine", KEY)
        assert scanner.indexing_tasks["mine"]["status"] == "cancelled"
    finally:
        scanner.indexing_tasks.pop("mine", None)
    save.assert_awaited_once_with("mine")
    finished.assert_not_awaited()


async def test_the_cache_clear_is_one_guarded_delete_and_a_lost_claim_is_raised_not_logged(fenced, monkeypatch):
    redis = MagicMock(scan=AsyncMock(return_value=(0, [b"codebase:src-1:a", b"codebase:src-1:b"])), eval=AsyncMock())
    monkeypatch.setattr(chromadb_storage, "get_async_redis_client", AsyncMock(return_value=redis))
    redis.eval.return_value = 2
    await _in(fenced, chromadb_storage._clear_redis_codebase_cache, "mine", source_id="src-1")  # control: the owner
    redis.eval.assert_awaited_once()
    redis.eval.return_value = None  # the takeover lands after the scan, before the DEL
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._clear_redis_codebase_cache, "mine", source_id="src-1")


async def test_a_delete_larger_than_one_chunk_goes_in_chunks_and_a_lost_claim_stops_the_rest(fenced, monkeypatch):
    monkeypatch.setattr(index_fence, "CACHE_DELETE_CHUNK", 2)
    names = [f"codebase:src-1:{i}" for i in range(5)]
    redis = MagicMock(eval=AsyncMock(side_effect=[2, 2, 1]))
    assert await _in(fenced, fenced_delete, redis, names) == 5  # control: every chunk ran, the counts add up
    keys_per_script = [call.args[1] - 2 for call in redis.eval.await_args_list]  # minus the claim's two keys
    assert keys_per_script == [2, 2, 1]
    redis = MagicMock(eval=AsyncMock(side_effect=[2, None, 2]))  # the takeover lands after the first chunk
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, fenced_delete, redis, names)
    assert redis.eval.await_count == 2  # the third chunk was never sent


async def test_each_hardcode_group_is_written_under_the_claim(fenced, monkeypatch):
    redis = MagicMock(eval=MagicMock(side_effect=["OK", None]))  # the takeover lands after the first group
    monkeypatch.setattr(chromadb_storage, "get_redis_connection", AsyncMock(return_value=redis))
    hardcodes = [{"type": "ip", "value": "a"}, {"type": "url", "value": "b"}]
    with pytest.raises(IndexLeaseLost):
        await _in(fenced, chromadb_storage._store_hardcodes_to_redis, hardcodes, "mine", source_id="src-1")
    assert redis.eval.call_count == 2  # the second group went through the guard, which refused it


async def test_the_guarded_script_mutates_only_while_the_run_owns_its_claim_in_a_real_redis():
    client = await _real_redis()
    source = f"src-{uuid.uuid4().hex}"
    key = index_dedup.source_key(source, None)
    claim, last = index_dedup.owner_keys(key)
    data = f"test:fenced:{uuid.uuid4().hex}"
    ctx = contextvars.copy_context()
    ctx.run(bind_run, source, None, "mine")
    try:
        await client.set(claim, "mine")
        await client.set(last, "mine")
        await client.set(data, "kept")
        assert await _in(ctx, fenced_set, client, data, "owner-wrote") and await client.get(data) == b"owner-wrote"
        await client.set(claim, "newer")  # taken over: the write is refused and the new owner's value stands
        with pytest.raises(IndexLeaseLost):
            await _in(ctx, fenced_set, client, data, "stale-wrote")
        with pytest.raises(IndexLeaseLost):
            await _in(ctx, fenced_delete, client, [data])
        assert await client.get(data) == b"owner-wrote"
        await client.delete(claim)
        await client.set(last, "newer")  # B finished and released: the empty claim is not A's licence (T31)
        with pytest.raises(IndexLeaseLost):
            await _in(ctx, fenced_delete, client, [data])
        await client.set(last, "mine")  # lapsed with nobody else since: still the owner's
        assert await _in(ctx, fenced_delete, client, [data]) == 1
        assert await fenced_delete(client, [data]) == 0  # outside a run the body runs unguarded
    finally:
        await client.delete(claim, last, data)
        await client.aclose()


async def test_a_run_whose_claim_was_taken_over_and_released_is_not_revived_by_its_renewal(monkeypatch):
    client = await _real_redis()
    key = index_dedup.source_key(f"src-{uuid.uuid4().hex}", None)
    claim, last = index_dedup.owner_keys(key)
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=client))
    try:
        await client.set(last, "mine")  # the claim lapsed, nobody took it: the renewal takes it again
        assert await index_dedup.refresh_run(key, "mine") is True and await client.get(claim) == b"mine"
        await client.delete(claim)
        await client.set(last, "newer")  # B claimed, finished and released
        assert await index_dedup.refresh_run(key, "mine") is False
        assert await client.get(claim) is None  # not revived: the claim stays free for the next run
    finally:
        await client.delete(claim, last, f"{index_dedup._BEAT_PREFIX}mine")
        await client.aclose()


def test_the_shortest_accepted_ttl_is_renewed_before_it_lapses():
    for ttl_s in (1, 2, 3, 120):
        assert index_dedup._keepalive_interval(ttl_s) <= ttl_s / 3 < ttl_s
    assert index_dedup.KEEPALIVE_INTERVAL_S == index_dedup._keepalive_interval(index_dedup.INDEX_CLAIM_TTL_S)


async def test_a_lost_claim_is_not_stamped_as_a_sign_of_life(monkeypatch):
    redis = MagicMock(eval=AsyncMock(return_value=0), set=AsyncMock(), get=AsyncMock(return_value=b"newer"))
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=redis))
    assert await index_dedup.refresh_run(KEY, "mine") is False
    redis.set.assert_not_awaited()  # the beat follows a successful renewal only


async def _marked(client, name: str) -> None:
    """Wait (bounded) until a write's in-flight mark is in Redis."""
    for _ in range(200):
        if await client.zcard(name):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the write was never marked in flight")


async def test_a_replacement_claim_is_refused_while_the_old_owners_write_is_in_flight_in_a_real_redis(monkeypatch):
    """Contrast (#22435): on the old code B claims at once and its data is then overwritten by A's late write."""
    client = await _real_redis()
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=client))
    source = f"src-{uuid.uuid4().hex}"
    key = index_dedup.source_key(source, None)
    claim, last = index_dedup.owner_keys(key)
    inflight, gate, store = index_dedup.inflight_key(key), asyncio.Event(), {}
    ctx = contextvars.copy_context()
    ctx.run(bind_run, source, None, "a")

    async def slow_write():
        await gate.wait()
        store["doc"] = "a"

    try:
        await client.set(claim, "a")
        await client.set(last, "a")
        writer = asyncio.get_running_loop().create_task(fenced_write(slow_write), context=ctx)
        await _marked(client, inflight)
        await client.delete(claim)  # A's claim lapsed while its write is still running
        assert await index_dedup._try_set(key, "b") is False  # B may not start writing beside it
        assert await client.get(claim) is None and await client.get(last) == b"a"
        gate.set()
        await writer
        assert await client.zcard(inflight) == 0 and store == {"doc": "a"}
        assert await index_dedup._try_set(key, "b") is True  # the write has landed: B owns the source
        store["doc"] = "b"
        assert store == {"doc": "b"}  # nothing of A's is still outstanding to overwrite it
    finally:
        await client.delete(claim, last, inflight)
        await client.aclose()


async def test_the_single_owner_path_marks_and_unmarks_its_write_and_a_lost_claim_writes_nothing(monkeypatch):
    client = await _real_redis()
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=client))
    source = f"src-{uuid.uuid4().hex}"
    key = index_dedup.source_key(source, None)
    claim, last = index_dedup.owner_keys(key)
    inflight, seen = index_dedup.inflight_key(key), []
    ctx = contextvars.copy_context()
    ctx.run(bind_run, source, None, "a")

    async def write():
        seen.append(await client.zcard(inflight))
        return "ok"

    try:
        assert await index_dedup._try_set(key, "a") is True  # control: nothing in flight, the claim is not refused
        assert await _in(ctx, fenced_write, write) == "ok" and seen == [1]
        assert await client.zcard(inflight) == 0
        assert await fenced_write(write) == "ok"  # outside a run it is just the call
        await client.set(claim, "b")  # taken over: the write is refused before it is issued and leaves no mark
        with pytest.raises(IndexLeaseLost):
            await _in(ctx, fenced_write, write)
        assert seen == [1, 0] and await client.zcard(inflight) == 0
    finally:
        await client.delete(claim, last, inflight)
        await client.aclose()


async def test_a_graph_write_in_flight_blocks_the_replacement_build_claim_in_a_real_redis(monkeypatch):
    from api.knowledge_code_indexing import graph_lease
    from services.knowledge.code_graph_records import WriteFenced, call_collection

    client = await _real_redis()
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=client))
    source = f"src-{uuid.uuid4().hex}"
    key = index_dedup.graph_key(source)
    claim, last = index_dedup.owner_keys(key)
    inflight, gate, store = index_dedup.inflight_key(key), asyncio.Event(), {}

    async def slow_upsert(**_):
        await gate.wait()
        store["node"] = "a"

    try:
        await client.set(claim, "a")
        await client.set(last, "a")
        writer = asyncio.ensure_future(call_collection(slow_upsert, lease=graph_lease(source, "a")))
        await _marked(client, inflight)
        await client.delete(claim)
        assert await index_dedup._try_set(key, "b") is False
        gate.set()
        await writer
        assert await index_dedup._try_set(key, "b") is True and store == {"node": "a"}
        with pytest.raises(WriteFenced):  # A, superseded, is refused before issuing anything
            await call_collection(slow_upsert, lease=graph_lease(source, "a"))
    finally:
        await client.delete(claim, last, inflight)
        await client.aclose()


class _MarkRedis:
    """Minimal async Redis for ``InflightWrite``: counts marks and renewals, records removals."""

    def __init__(self, gate: asyncio.Event | None = None) -> None:
        self.evals, self.removed, self._gate = 0, [], gate

    async def eval(self, *_args):
        self.evals += 1
        return 1

    async def zrem(self, _name, member):
        if self._gate is not None:
            await self._gate.wait()
        self.removed.append(member)


def _mark_redis(monkeypatch, redis, ttl=0.03, cap=0.1):
    monkeypatch.setattr(index_fence, "claim_redis", AsyncMock(return_value=redis))
    monkeypatch.setattr(index_fence, "INFLIGHT_TTL_S", ttl)
    monkeypatch.setattr(index_fence, "INFLIGHT_MAX_S", cap)


async def test_a_hung_write_stops_renewing_its_mark_past_the_cap_and_warns(monkeypatch, caplog):
    redis = _MarkRedis()
    _mark_redis(monkeypatch, redis, cap=0.3)  # wide margins: a loaded shard must not flake the under-cap control
    with caplog.at_level(logging.WARNING):
        async with index_fence.InflightWrite(KEY, "mine") as write:
            await eventually(lambda: redis.evals > 1)
            assert not write._renewer.done() and redis.evals > 1  # control: under the cap it renews
            await eventually(write._renewer.done)
            assert write._renewer.done()  # past the cap it stopped, so the mark lapses
            renewer_name = index_fence.InflightWrite._renew.__qualname__  # exact: the test's own name holds "renew"
            renewing = [t for t in asyncio.all_tasks() if not t.done() and t.get_coro().__qualname__ == renewer_name]
            assert not renewing  # no second renewer was spawned, so no further evals can run
    text = " ".join(r.getMessage() for r in caplog.records)
    assert KEY in text and "mine" in text and "no longer renewed" in text
    assert len(redis.removed) == 1  # a write that does settle still removes its mark


async def test_a_second_cancel_during_the_exit_still_removes_the_mark_and_is_reraised(monkeypatch):
    gate = asyncio.Event()
    redis = _MarkRedis()
    _mark_redis(monkeypatch, redis, ttl=30, cap=3600)

    async def body():
        async with index_fence.InflightWrite(KEY, "mine") as write:
            real = write._renewer

            async def stubborn():  # a renewer that is slow to unwind its cancel
                try:
                    await asyncio.sleep(30)
                except asyncio.CancelledError:
                    await gate.wait()

            real.cancel()
            write._renewer = asyncio.ensure_future(stubborn())
            await asyncio.sleep(30)

    task = asyncio.ensure_future(body())
    await asyncio.sleep(0.05)
    task.cancel()  # the first cancel: the exit starts and waits on the renewer
    await asyncio.sleep(0.05)
    task.cancel()  # the second cancel lands inside the exit
    await asyncio.sleep(0.05)
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(redis.removed) == 1  # the cleanup ran to completion and the cancellation was not swallowed
