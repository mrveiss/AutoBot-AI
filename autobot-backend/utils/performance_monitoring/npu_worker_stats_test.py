# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An NPU figure the worker did not report is absent, and nothing is concluded from it (#24111)."""

from contextlib import asynccontextmanager
from dataclasses import asdict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.monitoring_utils import _analyze_resource_utilization, _calculate_performance_score
from utils.hardware_metrics import HardwarePerformanceMonitor
from utils.performance_monitoring.analyzers import AlertAnalyzer, RecommendationGenerator
from utils.performance_monitoring.collectors import NPUCollector
from utils.performance_monitoring.metrics import NPUMetrics
from utils.performance_monitoring.monitor import PerformanceMonitor
from utils.performance_monitoring.npu_worker_stats import npu_metric_fields

FIGURES = tuple(npu_metric_fields({}))


async def _by_the_collector(answer: dict) -> NPUMetrics:
    collector = NPUCollector(npu_available=True)
    with patch.object(collector, "_get_worker_stats", AsyncMock(return_value=answer)):
        return await collector.collect()


async def _by_the_hardware_monitor(answer: dict) -> NPUMetrics:
    with patch.object(HardwarePerformanceMonitor, "_initialize_redis"):
        monitor = HardwarePerformanceMonitor()
    monitor.npu_available = True
    with patch.object(monitor, "_get_npu_worker_stats", AsyncMock(return_value=answer)):
        return await monitor.collect_npu_metrics()


both = pytest.mark.parametrize("collect", [_by_the_collector, _by_the_hardware_monitor])


@both
async def test_a_worker_that_does_not_answer_gives_no_figure(collect):
    metrics = await collect({})

    assert metrics.hardware_detected is True
    assert {name: getattr(metrics, name) for name in FIGURES} == dict.fromkeys(FIGURES)


@both
async def test_only_the_figure_the_worker_leaves_out_is_absent(collect):
    measured = {"utilization_percent": 0, "inference_count": 7, "thermal_state": "throttling"}
    metrics = await collect({"measured": measured})

    assert (metrics.utilization_percent, metrics.inference_count, metrics.thermal_state) == (0, 7, "throttling")
    assert (metrics.acceleration_ratio, metrics.power_efficiency_rating) == (None, None)


async def test_both_ask_the_route_that_every_worker_has():
    asked: list[str] = []

    @asynccontextmanager
    async def _answer(url: str):
        asked.append(url)
        yield MagicMock(status=200, json=AsyncMock(return_value={"measured": {"inference_count": 7}}))

    client = MagicMock()
    client.get = AsyncMock(side_effect=lambda url, **_: _answer(url))
    client.tracked_request = lambda _method, url, **_: _answer(url)
    with patch.object(HardwarePerformanceMonitor, "_initialize_redis"):
        monitor = HardwarePerformanceMonitor()

    with patch("utils.performance_monitoring.collectors.get_http_client", return_value=client):
        by_the_collector = await NPUCollector(npu_available=True)._get_worker_stats()
    with patch("utils.hardware_metrics.get_http_client", return_value=client):
        by_the_monitor = await monitor._get_npu_worker_stats()

    # The container worker has no /stats, and the figures are in /health on both.
    assert [url.rsplit("/", 1)[1] for url in asked] == ["health", "health"]
    assert by_the_collector == by_the_monitor == {"measured": {"inference_count": 7}}


@pytest.mark.parametrize("value", ["12", True, None, float("nan"), {}])
def test_what_is_not_a_number_is_not_a_figure(value):
    assert npu_metric_fields({"measured": {"acceleration_ratio": value}})["acceleration_ratio"] is None


def _metrics(**figures) -> NPUMetrics:
    return NPUMetrics(
        timestamp=1.0,
        hardware_detected=True,
        driver_available=True,
        openvino_support=True,
        **npu_metric_fields({"measured": figures}),
    )


def _hardware_monitor(metrics: NPUMetrics) -> HardwarePerformanceMonitor:
    with patch.object(HardwarePerformanceMonitor, "_initialize_redis"):
        monitor = HardwarePerformanceMonitor()
    monitor.npu_available = True
    monitor.npu_metrics_buffer.append(metrics)
    return monitor


@pytest.mark.parametrize(("figures", "count"), [({}, 0), ({"acceleration_ratio": 1.5}, 1)])
def test_an_alert_and_a_recommendation_need_a_measured_ratio(figures, count):
    metrics = _metrics(**figures)
    monitor = _hardware_monitor(metrics)
    alerts, alerts_of_the_other = [], []

    AlertAnalyzer({"npu_acceleration_target": 5.0}).analyze_npu(asdict(metrics), alerts)
    monitor._analyze_npu_performance(asdict(metrics), alerts_of_the_other)

    assert (len(alerts), len(alerts_of_the_other)) == (count, count)
    assert len(RecommendationGenerator().get_npu_recommendations(metrics)) == count
    assert len(monitor._get_npu_recommendations()) == count


def test_an_absent_figure_is_no_part_of_the_score_or_the_utilisation():
    system = {"cpu_load_1m": 0, "memory_usage_percent": 0, "cpu_usage_percent": 5}
    silent = {"npu": asdict(_metrics()), "system": system}

    assert _calculate_performance_score(silent) == _calculate_performance_score({"system": system}) == 100.0
    assert "npu" not in _analyze_resource_utilization(silent)
    measured = {"npu": asdict(_metrics(acceleration_ratio=2.5, utilization_percent=40)), "system": system}
    assert _calculate_performance_score(measured) == 75.0
    assert _analyze_resource_utilization(measured)["npu"] == 40


@pytest.mark.parametrize(
    ("metrics", "utilization", "ratio"),
    [(None, None, None), (_metrics(), None, None), (_metrics(utilization_percent=0, acceleration_ratio=4.2), 0, 4.2)],
)
def test_prometheus_is_told_what_is_absent(metrics, utilization, ratio):
    monitor = object.__new__(PerformanceMonitor)
    monitor._prometheus = MagicMock()
    monitor.npu_available = True

    monitor._push_npu_metrics_to_prometheus(metrics)

    monitor._prometheus.update_npu_metrics.assert_called_once_with(utilization=utilization, acceleration_ratio=ratio)


def test_the_log_summary_names_no_speedup_nobody_measured():
    for monitor in (object.__new__(PerformanceMonitor), object.__new__(HardwarePerformanceMonitor)):
        monitor.logger = MagicMock()

        monitor._log_performance_summary({"npu": asdict(_metrics())})

        monitor.logger.error.assert_not_called()
        assert "NPU" not in str(monitor.logger.info.call_args_list)
