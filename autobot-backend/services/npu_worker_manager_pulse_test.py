# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for NPU pulse-probe correctness check (GH#6739).

Covers:
- Consecutive pulse failures → DEGRADED state
- Continued failures → OFFLINE (unhealthy)
- Recovery: clean pulse after DEGRADED → ONLINE
- MVA-1399: Heartbeat reachability — stale last_heartbeat → failure class
"""

import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest

from models.npu_models import NPUWorkerDefinition, NPUWorkerStatus, WorkerStatus
from services import npu_worker_manager
from services.npu_worker_manager import NPUWorkerManager

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_worker_config(worker_id: str = "test-worker-1") -> NPUWorkerDefinition:
    return NPUWorkerDefinition(
        id=worker_id,
        name="Test Worker",
        url="http://127.0.0.1:8099",  # canonical: ignore py-hardcoded-url — test fixture/mock URL, not an executable default
        enabled=True,
        priority=5,
    )


def _make_manager(redis_client=None) -> NPUWorkerManager:
    """Construct an NPUWorkerManager with __init__ bypassed for heavy I/O."""
    mgr = NPUWorkerManager.__new__(NPUWorkerManager)
    mgr._workers = {}
    mgr._unreachable = {}
    mgr._worker_clients = {}
    mgr._health_check_task = None
    mgr._failover_monitor_task = None
    mgr._pulse_task = None
    mgr._running = False
    mgr._config_unread = False
    mgr._load_balancing_config = MagicMock()
    mgr._load_balancing_config.health_check_interval = 30
    mgr._load_balancing_config.timeout_seconds = 10
    mgr._worker_failure_counts = {}
    mgr._worker_next_check = {}
    mgr._pulse_canaries = {
        "default": {
            "match_prefixes": [],
            "canary_prompt": "Reply with exactly: PULSE_OK",
            "expected_token": "PULSE_OK",
        }
    }
    mgr._pulse_defaults = {
        "pulse_interval_seconds": 300,
        "pulse_timeout_seconds": 30,
        "degrade_after_failures": 3,
        "unhealthy_after_failures": 5,
        "latency_window": 20,
        "latency_throttle_multiplier": 3.0,
    }
    mgr.redis_client = redis_client
    # #12857: never name the real repo config — a save would write into the
    # working tree. These tests do not read it; they only need a path.
    mgr.config_file = Path(tempfile.gettempdir()) / "autobot-test-npu-workers.yaml"
    return mgr


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mgr():
    m = _make_manager(redis_client=fakeredis.FakeAsyncRedis())
    m._get_pool_median_latency = AsyncMock(return_value=None)  # no throttling verdict from timing noise
    cfg = _make_worker_config()
    m._workers[cfg.id] = cfg
    return m


@pytest.fixture
def online_status():
    return NPUWorkerStatus(id="test-worker-1", status=WorkerStatus.ONLINE)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def _seen(mgr, status: NPUWorkerStatus) -> None:
    """*status* as the health check stored it."""
    await mgr._store_worker_status(status.id, status)


async def _shown(mgr) -> WorkerStatus:
    return (await mgr._get_worker_status("test-worker-1")).status


async def _failures(mgr) -> int:
    return int(await mgr.redis_client.hget("npu:worker:test-worker-1:probe", "failures") or 0)


def _client(**answer) -> AsyncMock:
    return AsyncMock(
        check_health=AsyncMock(return_value={"status": "healthy", "loaded_models": ["gemma-3-4b"]}),
        run_inference=AsyncMock(return_value=answer),
    )


@pytest.fixture(autouse=True)
def _no_events(monkeypatch):
    monkeypatch.setattr(npu_worker_manager, "publish_event", AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("threshold", "state"),
    [("degrade_after_failures", WorkerStatus.DEGRADED), ("unhealthy_after_failures", WorkerStatus.OFFLINE)],
)
async def test_failures_in_a_row_mark_the_worker(mgr, online_status, threshold, state):
    """K consecutive failures mark the worker DEGRADED, M mark it OFFLINE."""
    mgr._worker_clients["test-worker-1"] = _client(error="inference failed")
    await _seen(mgr, online_status)
    times = int(mgr._pulse_defaults[threshold])

    for _ in range(times):
        await mgr._pulse_check_worker("test-worker-1")

    assert await _failures(mgr) == times
    assert await _shown(mgr) == state


@pytest.mark.asyncio
async def test_pulse_recovery_from_degraded(mgr, online_status):
    """A successful pulse after DEGRADED should restore the worker to ONLINE."""
    client_mock = _client(error="inference failed")
    mgr._worker_clients["test-worker-1"] = client_mock
    await _seen(mgr, online_status)
    for _ in range(int(mgr._pulse_defaults["degrade_after_failures"])):
        await mgr._pulse_check_worker("test-worker-1")
    assert await _shown(mgr) == WorkerStatus.DEGRADED

    client_mock.run_inference.return_value = {"output": "PULSE_OK"}
    await mgr._pulse_check_worker("test-worker-1")

    assert (await _failures(mgr), await _shown(mgr)) == (0, WorkerStatus.ONLINE)


@pytest.mark.asyncio
async def test_pulse_skips_offline_worker(mgr):
    """A worker its health check finds OFFLINE is not probed."""
    client_mock = AsyncMock()
    mgr._worker_clients["test-worker-1"] = client_mock
    await _seen(mgr, NPUWorkerStatus(id="test-worker-1", status=WorkerStatus.OFFLINE))

    await mgr._pulse_check_worker("test-worker-1")

    client_mock.run_inference.assert_not_called()
    client_mock.check_health.assert_not_called()


@pytest.mark.asyncio
async def test_get_healthy_workers_sorted_puts_degraded_last(mgr):
    """get_healthy_workers_sorted should return ONLINE workers before DEGRADED."""
    from models.npu_models import NPUWorkerDetails

    worker_a = NPUWorkerDetails(
        config=_make_worker_config("worker-a"),
        status=NPUWorkerStatus(id="worker-a", status=WorkerStatus.ONLINE),
    )
    worker_b = NPUWorkerDetails(
        config=_make_worker_config("worker-b"),
        status=NPUWorkerStatus(id="worker-b", status=WorkerStatus.DEGRADED),
    )
    worker_c = NPUWorkerDetails(
        config=_make_worker_config("worker-c"),
        status=NPUWorkerStatus(id="worker-c", status=WorkerStatus.OFFLINE),
    )

    async def fake_list_workers():
        return [worker_a, worker_b, worker_c]

    mgr.list_workers = fake_list_workers

    result = await mgr.get_healthy_workers_sorted()
    assert len(result) == 2  # OFFLINE excluded
    assert result[0].config.id == "worker-a"
    assert result[1].config.id == "worker-b"


# ---------------------------------------------------------------------------
# MVA-1399: Heartbeat reachability tests
# ---------------------------------------------------------------------------


def _status_with_heartbeat(age_seconds: float, worker_id: str = "test-worker-1") -> NPUWorkerStatus:
    """Build an ONLINE NPUWorkerStatus whose last_heartbeat is age_seconds old."""
    last_hb = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    return NPUWorkerStatus(id=worker_id, status=WorkerStatus.ONLINE, last_heartbeat=last_hb)


def test_check_heartbeat_reachability_fresh(mgr):
    """A heartbeat within the silence window should return None (reachable)."""
    status = _status_with_heartbeat(age_seconds=60)  # 60 s old, threshold 600 s
    result = mgr._check_heartbeat_reachability("test-worker-1", status)
    assert result is None


def test_check_heartbeat_reachability_stale(mgr):
    """A heartbeat older than the threshold should return 'heartbeat_stale'."""
    status = _status_with_heartbeat(age_seconds=700)  # 700 s > 600 s threshold
    result = mgr._check_heartbeat_reachability("test-worker-1", status)
    assert result == "heartbeat_stale"


def test_check_heartbeat_reachability_no_baseline(mgr):
    """A worker with last_heartbeat=None has no baseline — check is skipped."""
    status = NPUWorkerStatus(id="test-worker-1", status=WorkerStatus.ONLINE, last_heartbeat=None)
    result = mgr._check_heartbeat_reachability("test-worker-1", status)
    assert result is None


def test_check_heartbeat_reachability_disabled(mgr):
    """Setting heartbeat_max_silence_seconds to 0 disables the check."""
    mgr._pulse_defaults["heartbeat_max_silence_seconds"] = 0
    status = _status_with_heartbeat(age_seconds=9999)
    result = mgr._check_heartbeat_reachability("test-worker-1", status)
    assert result is None


def test_check_heartbeat_reachability_naive_datetime(mgr):
    """A tz-naive last_heartbeat is normalised safely; stale naive dt → stale."""
    # Deliberately tz-NAIVE: this test's subject is that a naive
    # last_heartbeat is normalised safely (#14181). `datetime.utcnow()` is
    # deprecated in 3.12, so the naive value is built from the tz-aware clock
    # and stripped -- same value, no deprecated call, intent preserved.
    naive_old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=700)
    status = NPUWorkerStatus(id="test-worker-1", status=WorkerStatus.ONLINE, last_heartbeat=naive_old)
    result = mgr._check_heartbeat_reachability("test-worker-1", status)
    assert result == "heartbeat_stale"


@pytest.mark.asyncio
async def test_stale_heartbeat_accumulates_failures_toward_degraded(mgr):
    """K consecutive stale-heartbeat checks mark the worker DEGRADED, without asking the worker."""
    mgr._pulse_defaults["heartbeat_max_silence_seconds"] = 600
    client_mock = _client(output="PULSE_OK")
    mgr._worker_clients["test-worker-1"] = client_mock
    await _seen(mgr, _status_with_heartbeat(age_seconds=700))
    degrade_k = int(mgr._pulse_defaults["degrade_after_failures"])

    for _ in range(degrade_k):
        await mgr._pulse_check_worker("test-worker-1")

    assert (await _failures(mgr), await _shown(mgr)) == (degrade_k, WorkerStatus.DEGRADED)
    client_mock.check_health.assert_not_called()
    client_mock.run_inference.assert_not_called()


@pytest.mark.asyncio
async def test_fresh_heartbeat_proceeds_to_inference(mgr):
    """A fresh heartbeat should not short-circuit; inference must be attempted."""
    mgr._pulse_defaults["heartbeat_max_silence_seconds"] = 600
    client_mock = _client(output="PULSE_OK")
    mgr._worker_clients["test-worker-1"] = client_mock
    await _seen(mgr, _status_with_heartbeat(age_seconds=60))

    await mgr._pulse_check_worker("test-worker-1")

    client_mock.check_health.assert_called_once()
    client_mock.run_inference.assert_called_once()


# ---------------------------------------------------------------------------
# #10697 — worker metrics producer (npu.worker.metrics.updated)
# ---------------------------------------------------------------------------


def _metrics_status(completed: int, failed: int, uptime: int, load: int) -> NPUWorkerStatus:
    return NPUWorkerStatus(
        id="m-worker",
        status=WorkerStatus.ONLINE,
        current_load=load,
        total_tasks_completed=completed,
        total_tasks_failed=failed,
        uptime_seconds=uptime,
        last_heartbeat=datetime.now(tz=timezone.utc),
    )


@pytest.mark.asyncio
async def test_build_worker_metrics_computes_real_rates():
    # _build_worker_metrics is now async (#10698); stub the Redis aggregation
    mgr = _make_manager()
    mgr._aggregate_avg_response_time_ms = AsyncMock(return_value=0.0)
    m = await mgr._build_worker_metrics("m-worker", _metrics_status(completed=90, failed=10, uptime=120, load=3))
    assert m.id == "m-worker"
    assert m.success_rate == 90.0  # 90 / (90+10) * 100
    assert m.requests_per_minute == 45.0  # 90 / (120s / 60) = 45/min
    assert m.peak_load == 3


@pytest.mark.asyncio
async def test_build_worker_metrics_no_traffic_defaults():
    mgr = _make_manager()
    mgr._aggregate_avg_response_time_ms = AsyncMock(return_value=0.0)
    m = await mgr._build_worker_metrics("m-worker", _metrics_status(completed=0, failed=0, uptime=0, load=0))
    assert m.success_rate == 100.0  # no tasks → treat as healthy
    assert m.requests_per_minute == 0.0


@pytest.mark.asyncio
async def test_store_worker_metrics_writes_correct_key():
    redis = AsyncMock()
    mgr = _make_manager(redis_client=redis)
    mgr.redis_client = redis
    mgr._aggregate_avg_response_time_ms = AsyncMock(return_value=0.0)
    m = await mgr._build_worker_metrics("m-worker", _metrics_status(50, 0, 60, 1))

    await mgr._store_worker_metrics("m-worker", m)

    args, _ = redis.setex.call_args
    assert args[0] == "npu:worker:m-worker:metrics"  # stored under the metrics key


@pytest.mark.asyncio
async def test_a_slow_worker_that_answers_is_not_marked(mgr, online_status):
    """#24384 review: one far slower than the pool's median, as a processor beside accelerators, stays ONLINE."""
    mgr._get_pool_median_latency = AsyncMock(return_value=0.001)
    mgr._get_pulse_p95_latency = AsyncMock(return_value=10.0)
    mgr._worker_clients["test-worker-1"] = _client(output="PULSE_OK")
    await _seen(mgr, online_status)

    for _ in range(int(mgr._pulse_defaults["unhealthy_after_failures"])):
        await mgr._pulse_check_worker("test-worker-1")

    assert (await _failures(mgr), await _shown(mgr)) == (0, WorkerStatus.ONLINE)


@pytest.mark.asyncio
async def test_a_busy_worker_is_not_probed_while_it_gets_on_and_is_when_it_stands_still(mgr, online_status):
    """The probe adds no work to a worker that finishes model calls; one that finishes none is still found."""
    client = _client(error="no answer")

    def _busy(finished: int) -> dict:
        return {
            "status": "healthy",
            "loaded_models": ["gemma-3-4b"],
            "model_calls": finished,
            "measured": {"queue_depth": 3},
        }

    mgr._worker_clients["test-worker-1"] = client
    await _seen(mgr, online_status)
    for finished in (4, 9, 12):
        client.check_health.return_value = _busy(finished)
        await mgr._pulse_check_worker("test-worker-1")
    client.run_inference.assert_not_called()

    await mgr._pulse_check_worker("test-worker-1")  # still 12

    client.run_inference.assert_called_once()
    assert await _failures(mgr) == 1
