# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""These files take the Redis port from the shared settings and do not state it (#23898)."""

from __future__ import annotations

import re

import pytest
from repo_tests._paths import repo_root

from autobot_shared.ssot_config import PortConfig

_INFRA = "autobot-infrastructure"
_TRACKER = f"{_INFRA}/shared/mcp/tools/mcp-autobot-tracker"
_FILES = {
    "autobot-backend/autobot_memory_graph/core.py": "port.redis",
    "autobot-backend/utils/hardware_metrics.py": "port.redis",
    "autobot-slm-backend/monitoring/business_intelligence_dashboard.py": "NetworkConstants.REDIS_PORT",
    f"{_INFRA}/autobot-slm-backend/scripts/bootstrap-slm.sh": "REDIS_PORT=${AUTOBOT_REDIS_PORT}",
    f"{_INFRA}/shared/config/ufw-defaults.sh": 'ufw allow "${AUTOBOT_REDIS_PORT}/tcp"',
    f"{_INFRA}/shared/scripts/utilities/npu_worker.py": "config.port.redis",
    f"{_TRACKER}/connection.cjs": "AUTOBOT_REDIS_PORT",
    f"{_TRACKER}/correlate-unfinished-tasks.cjs": "redisSocket()",
    f"{_TRACKER}/generate-insights.cjs": "redisSocket()",
    f"{_TRACKER}/ingest-conversation.cjs": "redisSocket()",
    f"{_TRACKER}/validate-fixes.cjs": "redisSocket()",
}
_PORT = re.compile(rf"(?<!\d){PortConfig.model_fields['redis'].default}(?!\d)")
_ADDRESS = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


#: What ufw-defaults.sh opened before it read the settings.
_OPEN_BY_DEFAULT = [22, 8443, 8001, 6379, 5432, 443, 80, 8080, 8081, 9001, 5900, 6080, 9090, 3001, 9100, 8000]


def _text(rel: str) -> str:
    return (repo_root() / rel).read_text(encoding="utf-8")


@pytest.mark.parametrize(("rel", "setting"), _FILES.items())
def test_the_file_reads_the_port_and_does_not_state_it(rel: str, setting: str) -> None:
    text = _text(rel)
    assert setting in text
    assert not _PORT.search(text)


@pytest.mark.parametrize("rel", [rel for rel in _FILES if rel.startswith(_TRACKER)])
def test_a_tracker_script_states_no_address(rel: str) -> None:
    assert not _ADDRESS.search(_text(rel))


def test_the_alert_rules_state_no_port_and_no_unresolved_variable() -> None:
    """The monitoring role copies the file as it is, and Prometheus expands no environment variable."""
    text = _text(f"{_INFRA}/shared/config/prometheus/alertmanager_rules.yml")
    assert "alert: RedisServerDown" in text
    assert not _PORT.search(text)
    assert "${" not in text


def test_the_firewall_opens_the_same_ports_when_nothing_is_configured() -> None:
    library = _text(f"{_INFRA}/shared/scripts/lib/ssot-config.sh")
    defaults = dict(re.findall(r'^: "\$\{(AUTOBOT_\w+_PORT):=(\d+)\}"', library, re.MULTILINE))
    script = _text(f"{_INFRA}/shared/config/ufw-defaults.sh")
    opened = re.findall(r'^\s+ufw allow "?(?:\$\{(\w+)\}|(\d+))/tcp"? comment', script, re.MULTILINE)
    assert [int(number or defaults[name]) for name, number in opened] == _OPEN_BY_DEFAULT


def test_a_stated_port_or_address_is_seen() -> None:
    port = PortConfig.model_fields["redis"].default
    assert _PORT.search(f"socket: {{ port: {port} }}")
    assert not _PORT.search(f"id=1{port}")
    assert _ADDRESS.search("host: '192.0.2.1'")
