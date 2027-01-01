# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""These files take the Redis port from the shared settings and do not state it (#23898)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from autobot_shared.ssot_config import PortConfig
from autobot_shared.ssot_tls import TLSConfig

_INFRA = "autobot-infrastructure"
_TRACKER = f"{_INFRA}/shared/mcp/tools/mcp-autobot-tracker"
_FILES = {
    "autobot-backend/autobot_memory_graph/core.py": "port.redis",
    "autobot-backend/utils/performance_monitoring/collectors.py": "port.redis",
    "autobot-slm-backend/monitoring/business_intelligence_dashboard.py": "NetworkConstants.REDIS_PORT",
    f"{_INFRA}/autobot-slm-backend/scripts/bootstrap-slm.sh": "REDIS_PORT=${AUTOBOT_REDIS_PORT}",
    f"{_INFRA}/shared/config/ufw-defaults.sh": 'ufw allow "${AUTOBOT_REDIS_PORT}/tcp"',
    f"{_INFRA}/shared/scripts/utilities/npu_worker.py": "config.port.redis",
    f"{_TRACKER}/connection.cjs": "AUTOBOT_REDIS_PORT",
    f"{_TRACKER}/correlate-unfinished-tasks.cjs": "redisClientOptions(",
    f"{_TRACKER}/generate-insights.cjs": "redisClientOptions(",
    f"{_TRACKER}/ingest-conversation.cjs": "redisClientOptions(",
    f"{_TRACKER}/validate-fixes.cjs": "redisClientOptions(",
}
_PORT = re.compile(rf"(?<!\d){PortConfig.model_fields['redis'].default}(?!\d)")
_ADDRESS = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")


#: What ufw-defaults.sh opened to everyone before it read the settings, without Grafana (#23899).
_OPEN_BY_DEFAULT = [22, 8443, 8001, 6379, 5432, 443, 80, 8080, 8081, 9001, 5900, 6080, 9090, 9100, 8000]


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


def test_the_firewall_opens_the_configured_grafana_port_to_the_slm_only() -> None:
    """3001 is the logging stack's own Grafana, on loopback; the rule is for the monitoring one (#23899)."""
    library = _text(f"{_INFRA}/shared/scripts/lib/ssot-config.sh")
    assert f': "${{AUTOBOT_GRAFANA_PORT:={PortConfig.model_fields["grafana"].default}}}"' in library
    exported = library.split("\nexport AUTOBOT_BACKEND_HOST", 1)[1].split("\n\n", 1)[0]
    assert "AUTOBOT_GRAFANA_PORT" in exported.split()
    script = _text(f"{_INFRA}/shared/config/ufw-defaults.sh")
    (rule,) = [line.strip() for line in script.splitlines() if "ufw allow" in line and "comment 'Grafana'" in line]
    assert rule.startswith('ufw allow from "${AUTOBOT_SLM_HOST}" to any port "${AUTOBOT_GRAFANA_PORT}" proto tcp')


def _shows_a_password(line: str) -> bool:
    """A ``(user/password)`` pair, or the shell putting the password's value there; its name alone is fine."""
    return bool(re.search(r"\(\w+/\w+\)|\$\{?GRAFANA_ADMIN_PASSWORD", line))


def test_the_logging_check_prints_no_password() -> None:
    lines = _text(f"{_INFRA}/shared/scripts/logging/quick-deploy-verification.sh").splitlines()
    (address,) = [line for line in lines if "Grafana Logs:" in line]
    assert "password GRAFANA_ADMIN_PASSWORD from" in address
    assert not _shows_a_password(address)


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ('echo "user admin, password GRAFANA_ADMIN_PASSWORD from docker/.env.secrets"', False),
        ('echo "password $GRAFANA_ADMIN_PASSWORD"', True),
        ('echo "password ${GRAFANA_ADMIN_PASSWORD:-unset}"', True),
        ('echo "(user/password)"', True),
    ],
)
def test_an_expanded_password_is_told_from_its_name(line: str, shown: bool) -> None:
    assert _shows_a_password(line) is shown


def test_the_shell_library_gives_the_backends_https_port_its_one_default() -> None:
    """The tracker's scripts need it, and the wrappers that start them source this library."""
    library = _text(f"{_INFRA}/shared/scripts/lib/ssot-config.sh")
    default = TLSConfig.model_fields["backend_tls_port"].default
    assert f': "${{AUTOBOT_BACKEND_TLS_PORT:={default}}}"' in library
    exported = library.split("\nexport AUTOBOT_BACKEND_HOST", 1)[1].split("\n\n", 1)[0]
    assert "AUTOBOT_BACKEND_TLS_PORT" in exported.split()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_tracker_trusts_the_deployments_ca_beside_the_usual_ones(tmp_path: Path) -> None:
    ca = tmp_path / "ca.pem"
    ca.write_text("deployment", encoding="utf-8")
    script = (
        f"const {{ backendCa }} = require({json.dumps(str(repo_root() / _TRACKER / 'connection.cjs'))});"
        "delete process.env.AUTOBOT_TLS_CA_PATH;"
        "const usual = backendCa();"
        f"process.env.AUTOBOT_TLS_CA_PATH = {json.dumps(str(ca))};"
        "const list = backendCa();"
        "console.log(JSON.stringify([usual === undefined, list.length > 1, list[list.length - 1]]));"
    )
    done = subprocess.run(  # noqa: S603
        ["node", "-e", script], capture_output=True, text=True, timeout=30, encoding="utf-8", check=True  # noqa: S607
    )
    assert json.loads(done.stdout) == [True, True, "deployment"]
    assert "ca: backendCa()," in _text(f"{_TRACKER}/validate-fixes.cjs")


def test_a_stated_port_or_address_is_seen() -> None:
    port = PortConfig.model_fields["redis"].default
    assert _PORT.search(f"socket: {{ port: {port} }}")
    assert not _PORT.search(f"id=1{port}")
    assert _ADDRESS.search("host: '192.0.2.1'")
