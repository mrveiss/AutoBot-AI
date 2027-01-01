# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Both performance monitors collect, store and summarise through the same code (#24526)."""

import threading
from contextlib import asynccontextmanager
from unittest.mock import MagicMock, patch

import pytest

from utils.hardware_metrics import HardwarePerformanceMonitor
from utils.performance_monitoring.collectors import ServiceCollector
from utils.performance_monitoring.reporting import persist_metrics, summarize_metrics

_CLIENT = "utils.performance_monitoring.collectors.get_http_client"


def _unreachable(asked: list) -> MagicMock:
    @asynccontextmanager
    async def _refuse(_method, _url, **kwargs):
        asked.append(kwargs)
        raise OSError("refused")
        yield

    return MagicMock(tracked_request=_refuse)


def _hardware_monitor() -> HardwarePerformanceMonitor:
    with patch.object(HardwarePerformanceMonitor, "_initialize_redis"):
        return HardwarePerformanceMonitor()


async def test_each_monitor_keeps_its_word_for_an_unreachable_service():
    asked: list = []
    with patch(_CLIENT, return_value=_unreachable(asked)):
        by_the_package = await ServiceCollector()._check_http_health("host", 1, "/")
        services = await _hardware_monitor().collect_service_performance_metrics()

    assert by_the_package == "offline"
    assert {s.status for s in services if s.service_name != "Redis"} == {"critical"}
    assert all(kwargs["suppress_error_log"] for kwargs in asked)


async def test_a_sample_is_stored_off_the_event_loop():
    threads: list = []
    client = MagicMock()
    client.pipeline.return_value.execute.side_effect = lambda: threads.append(threading.current_thread())

    await persist_metrics(client, {"gpu": {"utilization_percent": 1}, "npu": None}, 60)

    pipe = client.pipeline.return_value
    assert [call.args[0] for call in pipe.zadd.call_args_list] == ["performance_metrics:gpu"]
    assert threads and threads[0] is not threading.main_thread()


@pytest.mark.parametrize("client", [None, MagicMock(pipeline=MagicMock(side_effect=OSError("down")))])
async def test_storing_without_redis_raises_nothing(client):
    await persist_metrics(client, {"gpu": {"utilization_percent": 1}}, 60)


def test_the_summary_counts_the_healthy_services():
    metrics = {"services": [{"status": "healthy"}, {"status": "offline"}]}

    assert summarize_metrics(metrics) == "Services: 1/2 healthy"


@pytest.mark.parametrize(("status", "score"), [("healthy", 100.0), ("offline", 0.0), ("critical", 0.0)])
def test_a_service_that_is_down_scores_nothing(status, score):
    assert ServiceCollector()._calculate_health_score(status, 10.0) == score
