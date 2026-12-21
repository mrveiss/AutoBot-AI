# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18751: POST /api/batch-jobs/{job_id}/cancel is non-destructive and stops further processing."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from redis.exceptions import WatchError  # noqa: E402

import api.batch_jobs as _bj  # noqa: E402
from api.batch_jobs_run_route_test import _seed_job  # noqa: E402
from api.batch_jobs_schedules_test import _FakeRedis  # noqa: E402
from api.schemas_workflows import BatchJobStatus  # noqa: E402
from services.batch_job_store import Transition  # noqa: E402
from testkit.fake_redis_pipeline import FakePipeline  # noqa: E402

_USER = {"user_id": "test"}


class _LogRedis(_FakeRedis):
    """_FakeRedis whose log list is real, so a cancel's log entry can be read back."""

    def __init__(self):
        super().__init__()
        self._lists: dict[str, list] = {}

    def rpush(self, key, *values):
        self._lists.setdefault(key, []).extend(values)
        return len(self._lists[key])

    def lrange(self, key, start, end):
        return list(self._lists.get(key, []))


def _stored_status(redis, job_id):
    return json.loads(redis.get(_bj._get_job_key(job_id)))["status"]


@pytest.mark.asyncio
async def test_cancel_marks_cancelled_and_keeps_job_and_logs(monkeypatch):
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    redis.rpush(_bj._get_logs_key("job-1"), '{"timestamp": "2026-01-01T00:00:00Z", "level": "info", "message": "x"}')
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)

    result = await _bj.cancel_batch_job("job-1", current_user=_USER)

    assert result.status == BatchJobStatus.cancelled
    assert _stored_status(redis, "job-1") == "cancelled"  # the record is kept, not deleted
    assert "job-1" in redis.smembers("batch:jobs:all")  # still indexed
    assert redis.hget(_bj.ownership.owners_key(_bj.ownership.JOBS), "job-1") is not None  # owner kept
    logs = await _bj.get_job_logs("job-1", current_user=_USER)
    assert len(logs) == 2 and logs[-1].message == "Job job-1 cancelled"  # old log kept, cancel logged


@pytest.mark.asyncio
async def test_cancel_404_for_unknown_job(monkeypatch):
    redis = _LogRedis()
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)

    with pytest.raises(HTTPException) as exc_info:
        await _bj.cancel_batch_job("does-not-exist", current_user=_USER)

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_cancel_leaves_finished_job_unchanged(monkeypatch):
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.completed)
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)

    result = await _bj.cancel_batch_job("job-1", current_user=_USER)

    assert result.status == BatchJobStatus.completed
    assert _stored_status(redis, "job-1") == "completed"


def test_executor_does_not_start_a_cancelled_job(monkeypatch):
    import tasks.batch_job_tasks as bjt

    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.cancelled)
    monkeypatch.setattr(bjt, "get_redis_client", lambda database: redis)
    monkeypatch.setattr(bjt, "_execute_batch_job", lambda job: pytest.fail("a cancelled job must not execute"))

    assert bjt.run_batch_job.run("job-1") == {"status": "cancelled"}
    assert _stored_status(redis, "job-1") == "cancelled"


def test_executor_keeps_cancelled_when_cancelled_mid_run(monkeypatch):
    import tasks.batch_job_tasks as bjt

    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.pending)
    monkeypatch.setattr(bjt, "get_redis_client", lambda database: redis)

    def _cancel_during_run(job):
        _bj.cancel_job(redis, _bj._deserialize_job(redis.get(_bj._get_job_key("job-1"))))
        return {"done": True}

    monkeypatch.setattr(bjt, "_execute_batch_job", _cancel_during_run)

    assert bjt.run_batch_job.run("job-1") == {"status": "cancelled"}
    assert _stored_status(redis, "job-1") == "cancelled"


def test_executor_keeps_cancelled_when_cancelled_during_a_failing_run(monkeypatch):
    import tasks.batch_job_tasks as bjt

    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.pending)
    monkeypatch.setattr(bjt, "get_redis_client", lambda database: redis)

    def _cancel_then_fail(job):
        _bj.cancel_job(redis, _bj._deserialize_job(redis.get(_bj._get_job_key("job-1"))))
        raise RuntimeError("boom")

    monkeypatch.setattr(bjt, "_execute_batch_job", _cancel_then_fail)

    assert bjt.run_batch_job.run("job-1") == {"status": "cancelled"}
    assert _stored_status(redis, "job-1") == "cancelled"  # not overwritten with failed


def _stored_job(redis, job_id="job-1"):
    return _bj._deserialize_job(redis.get(_bj._get_job_key(job_id)))


def test_executor_start_loses_to_a_cancel_between_load_and_start(monkeypatch):
    import tasks.batch_job_tasks as bjt

    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.pending)
    monkeypatch.setattr(bjt, "get_redis_client", lambda database: redis)
    monkeypatch.setattr(bjt, "_execute_batch_job", lambda job: pytest.fail("a cancelled job must not execute"))
    real_load = bjt._load_job

    def _load_then_cancel(client, job_id):
        loaded = real_load(client, job_id)  # the executor holds a pending record ...
        _bj.cancel_job(client, _stored_job(client, job_id))  # ... and the cancel lands before _start_job
        return loaded

    monkeypatch.setattr(bjt, "_load_job", _load_then_cancel)

    assert bjt.run_batch_job.run("job-1") == {"status": "cancelled"}
    stored = _stored_job(redis)
    assert stored.status == BatchJobStatus.cancelled and stored.started_at is None  # never written as running


class _RacyRedis(_LogRedis):
    """The first transaction is hit by *flip* between its read and its EXEC (inside the WATCH window).

    The watch snapshot is the first read of the job record and the read inside the transaction the second;
    *flip* runs right after that second read returns, so EXEC finds the watched record changed.
    """

    def __init__(self, flip):
        super().__init__()
        self._flip = flip
        self.raced = False
        self._reads = None

    def pipeline(self, transaction=True):
        if self.raced:
            return FakePipeline(self, transaction=transaction)
        self._reads = 0
        return FakePipeline(self, transaction=transaction, detect_watch_conflicts=True)

    def get(self, key):
        value = super().get(key)
        if self._reads is not None:
            self._reads += 1
            if self._reads == 2:
                self._reads, self.raced = None, True
                self._flip(self)
        return value


def test_finish_loses_to_a_cancel_landing_inside_the_write_window():
    import tasks.batch_job_tasks as bjt

    redis = _RacyRedis(lambda r: _seed_job(r, job_id="job-1", status=BatchJobStatus.cancelled))
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    stale = _stored_job(redis)

    assert bjt._finish_job(redis, stale, BatchJobStatus.completed, "info", "done", progress=100) is Transition.REFUSED

    assert redis.raced and _stored_job(redis).status == BatchJobStatus.cancelled
    assert redis.lrange(_bj._get_logs_key("job-1"), 0, -1) == []  # no completion logged


def test_cancel_loses_to_a_job_finishing_inside_the_write_window():
    redis = _RacyRedis(lambda r: _seed_job(r, job_id="job-1", status=BatchJobStatus.completed))
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    stale = _stored_job(redis)

    result = _bj.cancel_job(redis, stale)

    assert redis.raced and result.status == BatchJobStatus.completed
    assert _stored_status(redis, "job-1") == "completed"
    assert redis.lrange(_bj._get_logs_key("job-1"), 0, -1) == []  # no cancel logged


def test_cancel_returns_the_stored_record_of_a_job_that_finished_before_it():
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    stale = _stored_job(redis)
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.failed)

    result = _bj.cancel_job(redis, stale)

    assert result.status == BatchJobStatus.failed and _stored_status(redis, "job-1") == "failed"


def test_transition_gives_up_loudly_when_the_record_never_stops_changing():
    from services.batch_job_store import transition_job

    class _AlwaysConflict(_LogRedis):
        def pipeline(self, transaction=True):
            return FakePipeline(self, execute_error=WatchError())

    redis = _AlwaysConflict()
    job = _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)

    with pytest.raises(RuntimeError, match="compare-and-set"):
        transition_job(redis, job, BatchJobStatus.completed, (BatchJobStatus.running,))
    assert _stored_status(redis, "job-1") == "running"


@pytest.mark.asyncio
async def test_run_route_409_for_a_cancelled_job(monkeypatch):
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.cancelled)
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)
    import tasks.batch_job_tasks as bjt

    monkeypatch.setattr(bjt.run_batch_job, "delay", lambda job_id: pytest.fail("a cancelled job must not be queued"))

    with pytest.raises(HTTPException) as exc_info:
        await _bj.run_batch_job_now("job-1", current_user=_USER)

    assert exc_info.value.status_code == 409


def test_cancel_racing_a_start_keeps_started_at():
    """The write is built from the record read inside the WATCH, not the caller's stale copy."""
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    stale = _stored_job(redis)  # the cancel loaded the job before it started: started_at is None
    assert stale.started_at is None
    started = stale.model_copy(update={"started_at": datetime.now(tz=timezone.utc)})
    redis.set(_bj._get_job_key("job-1"), started.model_dump_json())  # the executor's start lands first

    result = _bj.cancel_job(redis, stale)

    assert result.status == BatchJobStatus.cancelled
    assert result.started_at == started.started_at  # the returned (HTTP) job carries it too
    assert _stored_job(redis).started_at == started.started_at  # not overwritten with the stale None


def test_cancel_treats_a_corrupt_record_as_missing():
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    stale = _stored_job(redis)
    redis.set(_bj._get_job_key("job-1"), "{not json")

    assert _bj.cancel_job(redis, stale) is None
    assert redis.lrange(_bj._get_logs_key("job-1"), 0, -1) == []  # no cancel logged


def test_cancel_returns_none_for_a_record_deleted_before_it():
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    stale = _stored_job(redis)
    redis.delete(_bj._get_job_key("job-1"))

    assert _bj.cancel_job(redis, stale) is None
    assert redis.lrange(_bj._get_logs_key("job-1"), 0, -1) == []  # no cancel logged


@pytest.mark.asyncio
async def test_cancel_route_404_for_a_record_deleted_mid_cancel(monkeypatch):
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)
    monkeypatch.setattr(_bj, "cancel_job", lambda client, job: None)

    with pytest.raises(HTTPException) as exc:
        await _bj.cancel_batch_job("job-1", current_user=_USER)

    assert exc.value.status_code == 404


def test_executor_reports_a_record_deleted_mid_run_not_cancelled(monkeypatch):
    import tasks.batch_job_tasks as bjt

    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.pending)
    monkeypatch.setattr(bjt, "get_redis_client", lambda database: redis)

    def _delete_during_run(job):
        redis.delete(_bj._get_job_key("job-1"))
        return {"done": True}

    monkeypatch.setattr(bjt, "_execute_batch_job", _delete_during_run)

    assert bjt.run_batch_job.run("job-1") == {"status": "job_deleted"}
    assert redis.lrange(_bj._get_logs_key("job-1"), 0, -1)[-1].find("completed") == -1  # no completion logged


def test_start_reports_a_record_deleted_before_it():
    import tasks.batch_job_tasks as bjt

    redis = _LogRedis()
    job = _seed_job(redis, job_id="job-1", status=BatchJobStatus.pending)
    redis.delete(_bj._get_job_key("job-1"))

    assert bjt._start_job(redis, job) is Transition.MISSING
    assert job.status == BatchJobStatus.pending  # untouched


def test_cancel_final_reload_of_a_corrupt_record_is_none_not_a_raise():
    class _CorruptAfterLog(_LogRedis):
        corrupt = False

        def rpush(self, key, *values):
            self.corrupt = True  # the cancel was applied and logged; the reload that follows reads garbage
            return super().rpush(key, *values)

        def get(self, key):
            return "{not json" if self.corrupt else super().get(key)

    redis = _CorruptAfterLog()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)

    assert _bj.cancel_job(redis, _stored_job(redis)) is None


@pytest.mark.parametrize("raw", ["0", "-3"])
def test_cas_attempts_env_is_clamped_to_at_least_one(monkeypatch, raw):
    import importlib.util

    import services.batch_job_store as store

    monkeypatch.setenv("AUTOBOT_BATCH_JOB_CAS_ATTEMPTS", raw)
    spec = importlib.util.spec_from_file_location("_batch_job_store_clamp_probe", store.__file__)
    probe = importlib.util.module_from_spec(spec)  # a private copy: the shared module keeps its import-time value
    spec.loader.exec_module(probe)

    assert probe._CAS_ATTEMPTS == 1


_UNREADABLE = ["{not json", "null", "[]", '"a string"', "42", '{"job_id": 1}']


@pytest.mark.parametrize("raw", _UNREADABLE)
def test_deserialize_job_raises_one_error_type_for_any_unreadable_record(raw):
    from services.batch_job_store import UnreadableRecord, deserialize_job

    with pytest.raises(UnreadableRecord):
        deserialize_job(raw)
    with pytest.raises(UnreadableRecord):
        deserialize_job(raw.encode("utf-8"))
    with pytest.raises(UnreadableRecord):
        deserialize_job(b"\xff\xfe")


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", _UNREADABLE)
async def test_every_job_route_maps_an_unreadable_owned_record_to_404(monkeypatch, raw):
    redis = _DecodingRedis()  # the real client decodes (decode_responses=True): GET returns str
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    redis.set(_bj._get_job_key("job-1"), raw)
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)

    for route in (_bj.cancel_batch_job, _bj.get_batch_job, _bj.run_batch_job_now):
        with pytest.raises(HTTPException) as exc_info:
            await route("job-1", current_user=_USER)
        assert exc_info.value.status_code == 404, route.__name__
    assert redis.get(_bj._get_job_key("job-1")) == raw  # a refused route deletes nothing


class _DecodingRedis(_LogRedis):
    """A decode_responses=True client: GET and HGET return str, and GET on bad utf-8 raises UnicodeDecodeError."""

    def get(self, key):
        raw = super().get(key)
        return raw.decode("utf-8") if isinstance(raw, bytes) else raw

    def hget(self, key, field):
        raw = super().hget(key, field)
        return raw.decode("utf-8") if isinstance(raw, bytes) else raw


@pytest.mark.asyncio
@pytest.mark.parametrize("redis_cls", [_LogRedis, _DecodingRedis])
async def test_invalid_utf8_record_is_404_on_get_cancel_and_run_not_500(monkeypatch, redis_cls):
    redis = redis_cls()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    redis.set(_bj._get_job_key("job-1"), b"\xff\xfe{")
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)

    for route in (_bj.get_batch_job, _bj.cancel_batch_job, _bj.run_batch_job_now):
        with pytest.raises(HTTPException) as exc_info:
            await route("job-1", current_user=_USER)
        assert exc_info.value.status_code == 404, route.__name__


def _seed_unreadable(redis, owner="test"):
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running, owner=owner)
    redis.set(_bj._get_job_key("job-1"), b"\xff\xfe{")
    redis.set(_bj._get_logs_key("job-1"), "log")
    redis.sadd("batch:jobs:all", "job-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("redis_cls", [_LogRedis, _DecodingRedis])
async def test_owner_can_delete_an_unreadable_record(monkeypatch, redis_cls):
    redis = redis_cls()
    _seed_unreadable(redis)
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)

    result = await _bj.delete_batch_job("job-1", current_user=_USER)

    assert result["status"] == "success"
    assert redis.get(_bj._get_job_key("job-1")) is None
    assert redis.get(_bj._get_logs_key("job-1")) is None
    assert "job-1" not in redis.smembers("batch:jobs:all")
    assert redis.hget(_bj.ownership.owners_key(_bj.ownership.JOBS), "job-1") is None


@pytest.mark.asyncio
async def test_non_owner_cannot_delete_an_unreadable_record(monkeypatch):
    redis = _LogRedis()
    _seed_unreadable(redis, owner="someone-else")
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)

    with pytest.raises(HTTPException) as exc_info:
        await _bj.delete_batch_job("job-1", current_user=_USER)

    assert exc_info.value.status_code == 404
    assert redis.get(_bj._get_job_key("job-1")) == b"\xff\xfe{"
    assert redis.get(_bj._get_logs_key("job-1")) is not None
    assert "job-1" in redis.smembers("batch:jobs:all")
    owner = redis.hget(_bj.ownership.owners_key(_bj.ownership.JOBS), "job-1")
    assert owner == b"someone-else"  # _LogRedis is a raw-bytes client, the only one that can hold bad utf-8


@pytest.mark.asyncio
async def test_delete_of_an_absent_job_is_404(monkeypatch):
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: _LogRedis())

    with pytest.raises(HTTPException) as exc_info:
        await _bj.delete_batch_job("nope", current_user=_USER)

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_list_skips_an_unreadable_record_instead_of_failing(monkeypatch):
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    _seed_job(redis, job_id="job-2", status=BatchJobStatus.running)
    redis.set(_bj._get_job_key("job-1"), "null")
    monkeypatch.setattr(_bj, "get_redis_client", lambda database: redis)

    page = SimpleNamespace(offset=0, limit=50)
    result = await _bj.list_batch_jobs(status=None, job_type=None, pagination=page, current_user=_USER)

    assert [j.job_id for j in result.jobs] == ["job-2"]


@pytest.mark.parametrize("raw", _UNREADABLE)
def test_executor_and_dispatcher_treat_an_unreadable_record_as_missing(monkeypatch, raw):
    import tasks.batch_job_tasks as bjt

    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.pending)
    redis.set(_bj._get_job_key("job-1"), raw)
    monkeypatch.setattr(bjt, "get_redis_client", lambda database: redis)

    assert bjt.run_batch_job.run("job-1") == {"status": "error", "reason": "job_not_found"}
    assert bjt._blocking_status(redis, "sched-1", "job-1") is None


@pytest.mark.parametrize("raw", ["null", "[]"])
def test_cancel_treats_a_non_object_record_as_missing(raw):
    redis = _LogRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)
    stale = _stored_job(redis)
    redis.set(_bj._get_job_key("job-1"), raw)

    assert _bj.cancel_job(redis, stale) is None


class _FailingExecRedis(_LogRedis):
    """The first EXEC fails as a whole (a dropped connection); later ones apply."""

    def pipeline(self, transaction=True):
        self.pipes = getattr(self, "pipes", [])
        errors = [ConnectionError("exec failed")] if not self.pipes else []
        self.pipes.append(FakePipeline(self, transaction=transaction, execute_errors=errors))
        return self.pipes[-1]


def test_cancel_log_commits_in_the_same_transaction_as_the_status():
    redis = _FailingExecRedis()
    _seed_job(redis, job_id="job-1", status=BatchJobStatus.running)

    with pytest.raises(ConnectionError):
        _bj.cancel_job(redis, _stored_job(redis))

    assert _stored_status(redis, "job-1") == "running"  # a failure at commit leaves neither ...
    assert redis.lrange(_bj._get_logs_key("job-1"), 0, -1) == []

    assert _bj.cancel_job(redis, _stored_job(redis)).status == BatchJobStatus.cancelled  # ... so a retry does both
    assert [c[0] for c in redis.pipes[-1].executed[0]] == ["set", "rpush"]  # one EXEC carries the pair
    assert len(redis.lrange(_bj._get_logs_key("job-1"), 0, -1)) == 1
    _bj.cancel_job(redis, _stored_job(redis))
    assert len(redis.lrange(_bj._get_logs_key("job-1"), 0, -1)) == 1  # a repeat cancel adds no second entry


def test_executor_start_and_finish_logs_commit_with_their_status_change():
    import tasks.batch_job_tasks as bjt

    redis = _LogRedis()
    job = _seed_job(redis, job_id="job-1", status=BatchJobStatus.pending)
    redis.pipes = []
    real = redis.pipeline
    redis.pipeline = lambda transaction=True: redis.pipes.append(real(transaction)) or redis.pipes[-1]

    assert bjt._start_job(redis, job) is Transition.APPLIED
    assert bjt._finish_job(redis, job, BatchJobStatus.completed, "info", "done") is Transition.APPLIED

    assert [[c[0] for c in p.executed[0]] for p in redis.pipes] == [["set", "rpush"], ["set", "rpush"]]
