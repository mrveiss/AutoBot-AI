#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The advanced monitoring alerts system, asserted on its own results (#23563)."""

from datetime import datetime

import aiohttp

from tests.test_helpers import live_backend_url
from utils.monitoring_alerts import (
    Alert,
    AlertSeverity,
    AlertStatus,
    MetricAlertRule,
    get_alerts_manager,
)

CUSTOM_RULE_ID = "test_high_cpu_custom"


def _alert(rule_id: str, **overrides) -> Alert:
    fields = dict(
        rule_id=rule_id,
        rule_name="Test Alert",
        metric_path="test.metric",
        current_value=95.0,
        threshold=80.0,
        severity=AlertSeverity.HIGH,
        status=AlertStatus.ACTIVE,
        message="test alert",
        created_at=datetime.now(),
        updated_at=datetime.now(),
        tags=["test"],
    )
    fields.update(overrides)
    return Alert(**fields)


async def test_custom_rule_is_added_and_removed():
    """A custom rule shows up in the rule set once added and is gone once removed."""
    manager = get_alerts_manager()
    assert manager.get_alert_rules(), "the manager loaded no default alert rules"
    rule = MetricAlertRule(
        id=CUSTOM_RULE_ID,
        name="Test High CPU Alert",
        metric_path="vm0.stats.cpu_usage",
        threshold=75.0,
        operator="gt",
        severity=AlertSeverity.MEDIUM,
        duration=60,
        description="Test alert for high CPU usage",
        tags=["test", "cpu", "custom"],
    )
    manager.add_alert_rule(rule)
    try:
        assert CUSTOM_RULE_ID in manager.alert_rules
    finally:
        await manager.remove_alert_rule(CUSTOM_RULE_ID)
    assert CUSTOM_RULE_ID not in manager.alert_rules


async def test_alert_is_acknowledged_then_resolved():
    """An active alert is acknowledged, then leaves the active set once resolved."""
    manager = get_alerts_manager()
    rule = next((r for r in manager.alert_rules.values() if "cpu" in r.metric_path and r.operator == "gt"), None)
    assert rule is not None, "no default CPU greater-than rule to raise an alert from"
    alert = _alert(rule.id, rule_name=rule.name, metric_path=rule.metric_path, threshold=rule.threshold)
    manager.active_alerts[rule.id] = alert
    await manager._send_alert_notifications(alert)
    assert manager.acknowledge_alert(rule.id, "test_user"), "acknowledging an active alert failed"
    await manager._resolve_alert(rule.id)
    assert rule.id not in manager.active_alerts, "a resolved alert is still active"


async def test_log_channel_delivers_alert_and_recovery():
    """The enabled log channel reports both the alert and its recovery as delivered."""
    channel = get_alerts_manager().notification_channels.get("log")
    assert channel is not None and channel.enabled, "the log notification channel is missing or disabled"
    alert = _alert("test_notification", rule_name="Test Notification Alert")
    assert await channel.send_alert(alert), "the log channel did not deliver the alert"
    assert await channel.send_recovery(alert), "the log channel did not deliver the recovery"


async def test_api_integration():
    """GET /api/alerts/health answers 200 with a status and both counters."""
    async with aiohttp.ClientSession() as session:
        async with session.get(live_backend_url() + "/api/alerts/health") as response:
            assert response.status == 200, f"/api/alerts/health answered {response.status}"
            data = await response.json()
    assert data.get("status"), f"/api/alerts/health carries no status: {data}"
    assert "active_alerts_count" in data and "alert_rules_count" in data, data
