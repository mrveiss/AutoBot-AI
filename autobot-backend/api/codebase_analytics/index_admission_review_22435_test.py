# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
# flake8: noqa: F811 -- the imported pytest fixture is re-declared as a test parameter
"""Review follow-ups to the one-job-per-source admission (#22435): queue checks, retries, lost claims."""

import asyncio
import json
import logging
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from api.codebase_analytics import index_dedup, index_fence, index_target, progress_tracker
from api.codebase_analytics.endpoints import indexing, queue, shared
from api.codebase_analytics.index_one_job_per_source_22435_test import (  # noqa: F401 (fixture)
    SHORT_TTL_S,
    _fake_task,
    _queue_both,
    _seed_queue,
    _shared,
    _shared_is,
    _state,
    started,
    wait_until,
)
from api.source_scope import analysis_scope
from autobot_shared.eventually import eventually


@pytest.mark.asyncio
async def test_a_job_whose_claim_went_to_another_task_is_cancelled(started, monkeypatch):
    monkeypatch.setattr(index_dedup, "KEEPALIVE_INTERVAL_S", 0.01)
    await started.redis.set(f"{index_dedup._RUN_PREFIX}source:atlas", "t-other", nx=True, ex=SHORT_TTL_S)
    job = _fake_task()
    index_dedup.start_keepalive("source:atlas", "t1", job)
    await wait_until(job.cancelled)
    assert job.cancelled()


@pytest.mark.asyncio
async def test_a_mark_stored_by_redis_whose_reply_was_lost_can_still_be_released(started, monkeypatch):
    real_set = started.redis.set

    async def apply_then_lose_the_reply(*args, **kwargs):
        await real_set(*args, **kwargs)
        raise ConnectionError("reply lost")

    monkeypatch.setattr(started.redis, "set", apply_then_lose_the_reply)
    token = await index_dedup.claim_admission("source:atlas")
    mark = f"{index_dedup._QUEUED_PREFIX}source:atlas"
    assert await started.redis.get(mark) == token
    await index_dedup.release_queued("source:atlas", token)
    assert not await started.redis.exists(mark)


ATLAS = {"source_id": "atlas", "root_path": "/clone/atlas"}
BOREALIS = {"source_id": "borealis", "root_path": "/clone/borealis"}


@pytest.mark.asyncio
async def test_a_source_queued_by_another_worker_is_promoted_by_an_idle_worker(started):
    await _seed_queue(started.redis, [ATLAS])  # worker A queued it and exited; this worker is idle with an empty deque
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert (answer["status"], answer["position"]) == ("queued", 1)
    indexing._persist_queue_entry.assert_not_awaited()  # no duplicate enqueue
    await wait_until(lambda: len(started.launched) == 1)  # the scheduled promotion runs and starts it
    await wait_until(lambda: _shared_is(started.redis, []))  # the entry has left Redis: the promotion is done
    assert [s for _, s in started.launched] == ["atlas"] and await _shared(started.redis) == []  # once, out of Redis


@pytest.mark.asyncio
async def test_the_current_job_route_reports_an_entry_only_the_shared_queue_holds(started):
    await _seed_queue(started.redis, [ATLAS])
    body = json.loads((await indexing.get_current_indexing_job("atlas")).body)
    assert (body["status"], body["position"], body["task_id"]) == ("queued", 1, None)
    assert json.loads((await indexing.get_current_indexing_job("borealis")).body)["status"] == "idle"  # control


@pytest.mark.asyncio
async def test_the_queue_route_lists_the_shared_entries_after_this_workers(started, monkeypatch):
    monkeypatch.setattr(queue, "_active_tasks", {})
    indexing._index_queue.append(BOREALIS)
    await _seed_queue(started.redis, [BOREALIS, ATLAS])
    body = json.loads((await queue.get_index_queue()).body)
    assert [e["source_id"] for e in body["queue"]] == ["borealis", "atlas"] and body["queue_length"] == 2


@pytest.mark.asyncio
async def test_an_idle_worker_starts_nothing_while_another_worker_holds_the_sources_mark(started, monkeypatch):
    monkeypatch.setattr(indexing, "INDEX_CONTENDED_RETRY_S", 0)
    mark = f"{index_dedup._QUEUED_PREFIX}source:borealis"
    await started.redis.set(mark, "worker-a-token")  # A won the mark and has not appended its entry yet
    answer = await indexing.start_or_queue_index("borealis", "/clone/borealis")
    assert answer["status"] == "contended" and not started.launched
    assert not await started.redis.exists(f"{index_dedup._RUN_PREFIX}source:borealis")  # no claim was taken either
    await progress_tracker._persist_queue_entry(BOREALIS)  # A appends, then releases its mark
    await started.redis.delete(mark)
    assert (await indexing.start_or_queue_index("borealis", "/clone/borealis"))["status"] == "queued"
    await wait_until(lambda: len(started.launched) == 1)
    await wait_until(lambda: _shared_is(started.redis, []))  # the entry has left Redis: the promotion is done
    assert [s for _, s in started.launched] == ["borealis"]  # one accepted job for the concurrent requests


@pytest.mark.asyncio
async def test_an_entry_another_worker_already_consumed_is_not_launched_from_a_stale_local_copy(started):
    indexing._index_queue.append(dict(ATLAS))  # recovered into this worker; worker A started it, finished, took it out
    await indexing._start_next_queued_job()
    assert not started.launched and not indexing._index_queue
    indexing._index_queue.append({**ATLAS, "local_only": True})  # control: Redis never held this one
    await indexing._start_next_queued_job()
    await wait_until(lambda: len(started.launched) == 1)  # the drain schedules the job; it launches when the task runs
    assert [s for _, s in started.launched] == ["atlas"]


@pytest.mark.asyncio
async def test_an_entry_this_worker_wins_from_redis_is_launched_and_one_it_loses_is_not(started):
    await _queue_both(started.redis, [ATLAS])
    await indexing._start_next_queued_job()
    await wait_until(lambda: len(started.launched) == 1)
    assert [s for _, s in started.launched] == ["atlas"] and not indexing._index_queue


@pytest.mark.asyncio
async def test_recovery_keeps_the_first_of_byte_identical_entries_in_redis_and_in_memory(started):
    await _seed_queue(started.redis, [ATLAS, BOREALIS, ATLAS])
    await progress_tracker.recover_index_queue_into(asyncio.Lock(), indexing._index_queue)
    assert [e["source_id"] for e in indexing._index_queue] == ["atlas", "borealis"]
    assert await _shared(started.redis) == ["source:atlas", "source:borealis"]  # not [borealis, atlas]: the first stays


@pytest.mark.asyncio
async def test_recovery_keeps_the_durable_copy_of_a_source_already_queued_in_memory(started):
    indexing._index_queue.append(dict(BOREALIS))  # queued here after startup, before recovery ran
    await _seed_queue(started.redis, [BOREALIS, ATLAS])
    await progress_tracker.recover_index_queue_into(asyncio.Lock(), indexing._index_queue)
    assert [e["source_id"] for e in indexing._index_queue] == ["borealis", "atlas"]  # borealis is not appended twice
    assert await _shared(started.redis) == ["source:borealis", "source:atlas"]  # and its Redis entry survives


@pytest.mark.asyncio
async def test_a_contended_claim_keeps_the_queued_entry(started, monkeypatch):
    monkeypatch.setattr(indexing, "claim_run", AsyncMock(return_value=index_dedup.CONTENDED))
    job = {"source_id": "atlas", "root_path": "/clone/atlas"}
    assert await indexing._start_queued_entry(job) is False
    assert indexing._index_queue[0] == job
    indexing._persist_queue_entry.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_drain_that_leaves_work_queued_and_nothing_running_schedules_a_retry(started, monkeypatch):
    async def fail_and_requeue(job):
        await indexing._store_entry(job)
        return False

    monkeypatch.setattr(indexing, "_start_queued_entry", fail_and_requeue)
    chain = MagicMock()
    monkeypatch.setattr(indexing, "_drain_chain", chain)
    await _queue_both(started.redis, [ATLAS])
    await indexing._start_next_queued_job()
    chain.start.assert_called_once_with(indexing._drain_pass, indexing.KEEPALIVE_INTERVAL_S, indexing.INDEX_CLAIM_TTL_S)


@pytest.mark.asyncio
async def test_the_retry_chain_outlives_the_old_bound_survives_a_raising_pass_and_stops_when_nothing_waits(monkeypatch):
    outcomes = iter([True] * 3 + [ConnectionError("redis down")] + [True] * 3 + [False])
    delays, passes = [], []

    async def attempt():
        passes.append(1)
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome  # one failing pass must not end the chain
        return outcome

    async def record_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(shared.asyncio, "sleep", record_sleep)
    ttl = index_dedup.INDEX_CLAIM_TTL_S
    await shared.RetryChain("t")._run(attempt, index_dedup.KEEPALIVE_INTERVAL_S, ttl)
    assert len(passes) == 8 and max(delays) == ttl and delays == sorted(delays)  # backs off to the TTL, no give-up


@pytest.mark.asyncio
async def test_a_cancelled_pass_still_ends_the_chain(monkeypatch):
    async def cancelled():
        raise asyncio.CancelledError

    monkeypatch.setattr(shared.asyncio, "sleep", AsyncMock())
    with pytest.raises(asyncio.CancelledError):  # CancelledError is not swallowed by the retry guard
        await shared.RetryChain("t")._run(cancelled, 0, 0)


@pytest.mark.asyncio
async def test_a_second_start_while_a_chain_is_pending_runs_no_second_chain():
    runs, gate = [], asyncio.Event()

    async def attempt():
        runs.append(1)
        await gate.wait()  # the first chain stays pending
        return False

    chain = shared.RetryChain("t")
    chain.start(attempt, 0, 0)
    first = chain._task
    await asyncio.sleep(0)
    chain.start(attempt, 0, 0)
    await asyncio.sleep(0)
    assert chain._task is first and len(runs) == 1  # one chain, however many passes stall
    gate.set()
    await first
    chain.start(attempt, 0, 0)  # contrast: once it has ended, a new chain may start
    assert chain._task is not first
    await chain._task


@pytest.mark.asyncio
async def test_a_chain_task_of_a_closed_loop_does_not_block_a_new_chain_and_a_live_one_does():
    chain = shared.RetryChain("t")
    assert not chain.pending()  # no chain yet
    chain._task = MagicMock(done=lambda: False, get_loop=lambda: object())  # left behind by another (closed) loop
    assert not chain.pending()
    chain._task = MagicMock(done=lambda: False, get_loop=asyncio.get_running_loop)  # control: live on this loop
    assert chain.pending()


@pytest.mark.asyncio
async def test_a_scoped_request_finds_a_dev_root_entry_queued_before_the_scope_existed(started):
    root = "/dev/tree"
    await _seed_queue(started.redis, [{"source_id": None, "root_path": root}])  # the pre-#23166 shape: no source id
    answer = await indexing.start_or_queue_index(analysis_scope(root), root)
    assert (answer["status"], answer["position"]) == ("queued", 1)  # not started beside the queued entry
    indexing._persist_queue_entry.assert_not_awaited()
    await wait_until(lambda: len(started.launched) == 1)
    assert [s for _, s in started.launched] == [analysis_scope(root)]  # the one run, from the legacy entry


@pytest.mark.asyncio
async def test_an_idle_worker_with_only_shared_work_left_retries_the_drain(started, monkeypatch):
    monkeypatch.setattr(indexing, "_drain_once", AsyncMock(return_value=False))
    chain = MagicMock()
    monkeypatch.setattr(indexing, "_drain_chain", chain)
    await indexing._start_next_queued_job()
    chain.start.assert_not_called()  # nothing anywhere: no retry
    await _seed_queue(started.redis, [ATLAS])  # an empty deque must not hide an entry only Redis holds
    await indexing._start_next_queued_job()
    chain.start.assert_called_once()


@pytest.mark.asyncio
async def test_the_contended_retry_delay_is_finite_and_short(monkeypatch):
    monkeypatch.setenv("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", "inf")
    assert index_dedup._contended_retry_s() == index_dedup._CONTENDED_RETRY_MAX_S
    monkeypatch.setenv("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", "0")
    assert index_dedup._contended_retry_s() == 0.0
    monkeypatch.setenv("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", "nan")
    assert index_dedup._contended_retry_s() == index_dedup.INDEX_CONTENDED_RETRY_DEFAULT_S


@pytest.mark.asyncio
async def test_a_local_copy_another_worker_consumed_is_not_reported_queued_and_a_new_request_starts(started):
    indexing._index_queue.append(dict(ATLAS))  # recovered here; worker A started it and took it out of Redis
    assert await index_dedup.find_queued("source:atlas", indexing._index_queue) is None
    await indexing.start_or_queue_index("atlas", "/clone/atlas")
    await wait_until(lambda: len(started.launched) == 1)  # the stale copy is dropped by the drain, the new entry runs
    assert [s for _, s in started.launched] == ["atlas"]


@pytest.mark.asyncio
async def test_a_local_copy_redis_still_holds_or_never_held_is_reported_queued(started):
    await _queue_both(started.redis, [ATLAS])
    assert await index_dedup.find_queued("source:atlas", indexing._index_queue) == 1
    indexing._index_queue.clear()
    indexing._index_queue.append({**BOREALIS, indexing._LOCAL_ONLY: True})  # control: Redis never could hold it
    assert await index_dedup.find_queued("source:borealis", indexing._index_queue) == 1


@pytest.mark.asyncio
async def test_a_local_copy_is_kept_with_a_warning_when_redis_cannot_be_asked(started, monkeypatch, caplog):
    indexing._index_queue.append(dict(ATLAS))
    monkeypatch.setattr(progress_tracker, "_queue_entry_in_redis", AsyncMock(return_value=None))
    with caplog.at_level(logging.WARNING):
        assert await index_dedup.find_queued("source:atlas", indexing._index_queue) == 1
    assert "source:atlas" in " ".join(r.getMessage() for r in caplog.records)


async def _run_elsewhere(started, source_id="atlas"):
    await started.redis.set(f"{index_dedup._RUN_PREFIX}source:{source_id}", "t-remote")
    started.states["t-remote"] = {**_state("running", 0), "source_id": source_id, "progress": {"current": 3}}


@pytest.mark.asyncio
async def test_a_poll_resolves_a_source_running_on_another_worker_instead_of_idle(started):
    await _run_elsewhere(started)
    body = json.loads((await indexing.get_current_indexing_job("atlas")).body)
    assert (body["has_active_job"], body["task_id"], body["status"]) == (True, "t-remote", "running")
    assert body["progress"] == {"current": 3} and body["source_id"] == "atlas"
    assert json.loads((await indexing.get_current_indexing_job("borealis")).body)["status"] == "idle"  # control


@pytest.mark.asyncio
@pytest.mark.parametrize("local_job_done", [False, True], ids=["running_job_of_another_source", "finished_job"])
async def test_the_other_source_fallbacks_resolve_the_remote_run_before_idle(started, monkeypatch, local_job_done):
    await _run_elsewhere(started)
    local = _fake_task()
    if local_job_done:
        local.cancel()
        await asyncio.sleep(0)
    started.states["t-local"] = {"status": "running", "source_id": "borealis"}
    monkeypatch.setattr(indexing, "_current_indexing_task_id", "t-local")
    monkeypatch.setattr(indexing, "_active_tasks", {"t-local": local})
    body = json.loads((await indexing.get_current_indexing_job("atlas")).body)
    assert (body["has_active_job"], body["task_id"]) == (True, "t-remote")
    assert json.loads((await indexing.get_current_indexing_job("cirrus")).body)["status"] == "idle"  # control


def _clock(monkeypatch, ttl=30):
    now = [0.0]
    monkeypatch.setattr(index_dedup, "_now", lambda: now[0])
    monkeypatch.setattr(index_dedup, "INDEX_CLAIM_TTL_S", ttl)
    monkeypatch.setattr(index_dedup, "KEEPALIVE_INTERVAL_S", ttl / 3)  # cancel at TTL - interval = 20
    return now


def _renewals(monkeypatch, *answers):
    queue = iter(answers)
    monkeypatch.setattr(index_dedup, "refresh_run", AsyncMock(side_effect=lambda *_: next(queue)))


@pytest.mark.asyncio
async def test_one_failed_renewal_followed_by_a_success_keeps_the_run(monkeypatch):
    now = _clock(monkeypatch)
    _renewals(monkeypatch, None, True)
    now[0] = 10.0
    assert await index_dedup._renewal_outcome("source:atlas", "t1", 0.0) == (True, 0.0)  # retried at the next beat
    now[0] = 20.0
    assert await index_dedup._renewal_outcome("source:atlas", "t1", 0.0) == (True, 20.0)  # confirmed: the clock resets


@pytest.mark.asyncio
async def test_failures_spanning_the_claim_ttl_cancel_the_run(monkeypatch):
    now = _clock(monkeypatch)
    _renewals(monkeypatch, None, None, None)
    outcomes = []
    for now[0] in (10.0, 15.0, 20.0):  # 20 = TTL - one beat: cancelled before the lapse
        outcomes.append(await index_dedup._renewal_outcome("source:atlas", "t1", 0.0))
    assert [keep for keep, _ in outcomes] == [True, True, False]


@pytest.mark.asyncio
async def test_a_superseded_renewal_cancels_at_once(monkeypatch):
    now = _clock(monkeypatch)
    _renewals(monkeypatch, False)
    now[0] = 1.0
    assert await index_dedup._renewal_outcome("source:atlas", "t1", 0.0) == (False, 0.0)


@pytest.mark.asyncio
async def test_a_job_survives_one_failed_beat_but_not_a_run_of_them(started, monkeypatch):
    monkeypatch.setattr(index_dedup, "KEEPALIVE_INTERVAL_S", 0.01)
    monkeypatch.setattr(index_dedup, "INDEX_CLAIM_TTL_S", 0.08)
    answers = iter([None, True, True, True])
    refresh = AsyncMock(side_effect=lambda *_: next(answers, True))
    monkeypatch.setattr(index_dedup, "refresh_run", refresh)
    survivor = _fake_task()
    index_dedup.start_keepalive("source:atlas", "t1", survivor)
    await eventually(lambda: refresh.await_count >= 4)  # the failed beat and the three that followed it all ran
    assert not survivor.cancelled()  # one transient failure is not a loss
    monkeypatch.setattr(index_dedup, "refresh_run", AsyncMock(return_value=None))
    cut_off = _fake_task()
    index_dedup.start_keepalive("source:borealis", "t2", cut_off)
    await wait_until(cut_off.cancelled)
    assert cut_off.cancelled()


@pytest.mark.asyncio
async def test_an_acquire_exception_is_retried_once_then_refused_never_a_local_claim(started, monkeypatch, caplog):
    monkeypatch.setattr(started.redis, "eval", AsyncMock(side_effect=ConnectionError("boom")))
    with caplog.at_level(logging.WARNING):
        assert await index_dedup.claim_run("source:atlas", "t1") == index_dedup.CONTENDED
    assert started.redis.eval.await_count == 2 and "boom" in " ".join(r.getMessage() for r in caplog.records)
    assert "source:atlas" not in index_dedup._local_only and "source:atlas" not in index_dedup._running
    answers = iter([ConnectionError("blip"), 1])  # contrast: one failure then an answer is a normal claim
    monkeypatch.setattr(started.redis, "eval", AsyncMock(side_effect=lambda *_: _raise_or(next(answers))))
    assert await index_dedup.claim_run("source:borealis", "t2") is None
    assert "source:borealis" in index_dedup._running and "source:borealis" not in index_dedup._local_only
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=None))
    monkeypatch.setattr(index_dedup.config.redis, "enabled", True)  # enabled but no client: refused, retryable
    assert await index_dedup.claim_run("source:cirrus", "t3") == index_dedup.CONTENDED
    assert "source:cirrus" not in index_dedup._local_only and "source:cirrus" not in index_dedup._running
    monkeypatch.setattr(index_dedup.config.redis, "enabled", False)  # contrast: disabled by config is local-only
    assert await index_dedup.claim_run("source:cirrus", "t3") is None
    assert index_dedup._local_only["source:cirrus"] == "t3"
    assert await index_dedup.holds_run("source:cirrus", "t3") is True
    await index_dedup.release_run("source:cirrus", "t3")
    assert "source:cirrus" not in index_dedup._local_only and "source:cirrus" not in index_dedup._running


def _raise_or(answer):
    if isinstance(answer, Exception):
        raise answer
    return answer


@pytest.mark.asyncio
async def test_a_status_poll_never_releases_a_dead_holders_claim(started):
    claim = f"{index_dedup._RUN_PREFIX}source:atlas"
    await started.redis.set(claim, "t-dead", nx=True, ex=SHORT_TTL_S)
    started.states["t-dead"] = {"status": "completed"}
    assert await index_target.remote_running_body("atlas") is None
    assert await started.redis.get(claim) == "t-dead"  # a read-only poll leaves the claim for a claimer to release
    assert await index_dedup.running_task_for("source:atlas") is None  # contrast: a claimer does release it
    assert not await started.redis.exists(claim)


@pytest.mark.asyncio
async def test_a_status_poll_answers_for_a_live_holder_on_another_worker(started):
    await started.redis.set(f"{index_dedup._RUN_PREFIX}source:atlas", "t-live", nx=True, ex=SHORT_TTL_S)
    started.states["t-live"] = {"status": "running", "updated_at": datetime.now(tz=timezone.utc).isoformat()}
    body = await index_target.remote_running_body("atlas")
    assert body["has_active_job"] is True and body["task_id"] == "t-live"


@pytest.mark.asyncio
async def test_a_clamped_contended_retry_delay_is_reported(monkeypatch, caplog):
    monkeypatch.setenv("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", "99")
    with caplog.at_level(logging.WARNING):
        assert index_dedup._contended_retry_s() == index_dedup._CONTENDED_RETRY_MAX_S
    assert "out of range" in " ".join(r.getMessage() for r in caplog.records)
    caplog.clear()
    monkeypatch.setenv("AUTOBOT_CODEBASE_INDEX_CONTENDED_RETRY_S", "2")  # contrast: in range, silent
    with caplog.at_level(logging.WARNING):
        assert index_dedup._contended_retry_s() == 2.0
    assert not caplog.records


@pytest.mark.asyncio
async def test_the_second_acquire_attempt_waits_the_contended_retry_delay(monkeypatch):
    redis, sleeps = MagicMock(), []
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=redis))
    monkeypatch.setattr(index_dedup, "_acquire", AsyncMock(side_effect=[ConnectionError("blip"), 1]))
    backoff = AsyncMock(side_effect=lambda: sleeps.append(index_dedup.INDEX_CONTENDED_RETRY_S))
    monkeypatch.setattr(index_dedup, "_backoff", backoff)
    assert await index_dedup._try_set("source:atlas", "mine") is True
    assert sleeps == [index_dedup.INDEX_CONTENDED_RETRY_S]  # one backoff, only between the two attempts


@pytest.mark.asyncio
async def test_an_acquire_applied_by_redis_whose_reply_was_lost_is_won_on_the_retry(started, monkeypatch):
    monkeypatch.setattr(index_dedup, "INDEX_CONTENDED_RETRY_S", 0)
    real_eval, calls = started.redis.eval, []

    async def apply_then_lose_the_reply(script, numkeys, *args):
        calls.append(script)
        result = await real_eval(script, numkeys, *args)
        if len(calls) == 1:
            raise ConnectionError("reply lost")
        return result

    monkeypatch.setattr(started.redis, "eval", apply_then_lose_the_reply)
    assert await index_dedup.claim_run("source:atlas", "t-mine") is None  # the claim names this task: it is ours
    assert await started.redis.get(f"{index_dedup._RUN_PREFIX}source:atlas") == "t-mine"
    await started.redis.set(f"{index_dedup._RUN_PREFIX}source:borealis", "t-other")  # contrast: another task's claim
    started.states["t-other"] = _state("running", 1)
    assert await index_dedup.claim_run("source:borealis", "t-mine") == "t-other"


@pytest.mark.asyncio
async def test_a_run_that_cannot_be_checked_is_not_reported_as_superseded(started, monkeypatch):
    fence = index_fence.RunFence("atlas", None, "t-mine")
    await started.redis.set(f"{index_dedup._RUN_PREFIX}source:atlas", "t-other")
    with pytest.raises(index_fence.IndexLeaseLost) as taken:  # a confirmed takeover
        await fence.ensure()
    assert not isinstance(taken.value, index_fence.IndexLeaseUnverifiable)
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=None))
    with pytest.raises(index_fence.IndexLeaseUnverifiable):  # Redis cannot answer
        await fence.ensure()


@pytest.mark.asyncio
async def test_a_fenced_write_refuses_when_redis_is_enabled_but_has_no_client(monkeypatch):
    monkeypatch.setattr(index_dedup, "_redis", AsyncMock(return_value=None))
    monkeypatch.setattr(index_dedup, "_local_only", {})
    monkeypatch.setattr(index_dedup.config.redis, "enabled", True)
    with pytest.raises(index_fence.IndexLeaseUnverifiable):  # nothing is marked, nothing is written
        async with index_fence.InflightWrite("source:atlas", "t-mine"):
            pytest.fail("the write must not start")
    monkeypatch.setattr(index_dedup.config.redis, "enabled", False)  # contrast: a local claim writes unmarked
    monkeypatch.setattr(index_dedup, "_local_only", {"source:atlas": "t-mine"})
    async with index_fence.InflightWrite("source:atlas", "t-mine"):
        pass
