#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The metrics and monitoring system, asserted on its own results (#23563)."""

import asyncio
import sys

import aiohttp
import pytest

from autobot_shared.ssot_config import config

sys.path.append(config.project_root)

from metrics.system_monitor import system_monitor
from metrics.workflow_metrics import workflow_metrics
from tests.test_helpers import live_auth_headers, live_backend_url

STEPS = [
    ("validate_target", "security_scanner"),
    ("network_discovery", "network_discovery"),
    ("port_scan", "security_scanner"),
    ("generate_report", "orchestrator"),
    ("store_results", "knowledge_manager"),
]
STEP_SECONDS = 0.05
MONITOR_SAMPLE_SECONDS = 3


async def test_workflow_metrics():
    """Five timed steps and a recorded resource sample end in a completed, fully successful workflow."""
    workflow_id = "test_workflow_123"
    workflow_metrics.start_workflow_tracking(
        workflow_id,
        {
            "user_message": "Test security scan workflow",
            "complexity": "security_scan",
            "total_steps": len(STEPS),
            "agents_involved": ["security_scanner", "network_discovery", "orchestrator"],
        },
    )
    for step_id, agent_type in STEPS:
        workflow_metrics.start_step_timing(workflow_id, step_id, agent_type)
        await asyncio.sleep(STEP_SECONDS)
        workflow_metrics.end_step_timing(workflow_id, step_id, success=True)
    workflow_metrics.record_resource_usage(
        workflow_id,
        {"cpu_percent": 45.2, "memory_mb": 512.8, "memory_percent": 25.6, "disk_percent": 67.3},
    )
    workflow_metrics.record_approval_wait_time(workflow_id, 15000)

    final_stats = workflow_metrics.end_workflow_tracking(workflow_id, "completed")

    assert final_stats is not None, "ending a tracked workflow returned no statistics"
    assert final_stats.total_steps == len(STEPS)
    assert final_stats.completed_steps == len(STEPS)
    assert final_stats.success_rate == pytest.approx(100.0)
    assert final_stats.total_duration_ms >= len(STEPS) * STEP_SECONDS * 1000 * 0.5


async def test_system_monitoring():
    """The monitor reports live resource figures, a health verdict and a summary after sampling."""
    current = system_monitor.get_current_metrics()
    for key in ("cpu_percent", "memory_percent", "disk_percent"):
        assert 0 <= current[key] <= 100, f"{key} is {current.get(key)!r}"

    detailed = await system_monitor.collect_system_metrics()
    assert detailed["cpu"]["count"] >= 1
    assert detailed["memory"]["total_mb"] > 0
    assert detailed["disk"]["free_gb"] >= 0

    threshold_check = system_monitor.check_resource_thresholds()
    assert threshold_check["status"], "the threshold check carries no status"
    assert isinstance(threshold_check["critical_alerts"], list)
    assert isinstance(threshold_check["warnings"], list)

    await system_monitor.start_monitoring()
    try:
        await asyncio.sleep(MONITOR_SAMPLE_SECONDS)
    finally:
        await system_monitor.stop_monitoring()

    summary = system_monitor.get_resource_summary(1)
    assert "system" in summary, f"the resource summary has no system section: {list(summary)}"
    assert summary["data_points"] >= 1, "monitoring collected no sample"


@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/metrics/system/current",
        "/api/metrics/performance/summary",
        "/api/metrics/dashboard",
    ],
)
async def test_metrics_api_integration(endpoint):
    """Each metrics endpoint answers 200 with a JSON object."""
    async with aiohttp.ClientSession(headers=live_auth_headers()) as session:
        async with session.get(live_backend_url() + endpoint) as response:
            assert response.status == 200, f"{endpoint} answered {response.status}"
            body = await response.json()
    assert isinstance(body, dict), f"{endpoint} returned {type(body).__name__}, not an object"
