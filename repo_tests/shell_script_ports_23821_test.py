# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shell scripts that load the shared settings take their service ports from them (#23821).

The frontend deploy scripts started the server on ``AUTOBOT_FRONTEND_PORT`` but stopped it and checked it on a
literal 5173, so any other port read as a failed deployment.
"""

import re

import pytest
from repo_tests._paths import repo_root

from autobot_shared.ssot_config import PortConfig

_ROOT = repo_root()
_SHARED = "autobot-infrastructure/shared"
_LIB = f"{_SHARED}/scripts/lib/ssot-config.sh"
_INSTALL_SLM = f"{_SHARED}/scripts/install-slm.sh"
_SCRIPTS = (
    f"{_SHARED}/scripts/bulletproof-frontend/deploy-bulletproof-frontend.sh",
    f"{_SHARED}/scripts/bulletproof-frontend/test-bulletproof-architecture.sh",
    f"{_SHARED}/scripts/bulletproof-frontend/zero-downtime-update.sh",
    f"{_SHARED}/scripts/check_status.sh",
    f"{_SHARED}/scripts/infrastructure/deploy_browser_vnc_services.sh",
    _INSTALL_SLM,
    f"{_SHARED}/scripts/setup_browser_vnc.sh",
    f"{_SHARED}/scripts/test_startup_coordinator.sh",
    f"{_SHARED}/scripts/testing/test_desktop_setup.sh",
    f"{_SHARED}/scripts/testing/test_file_upload.sh",
    f"{_SHARED}/scripts/utilities/activate-mcp-bridges.sh",
    f"{_SHARED}/scripts/utilities/prevent-local-frontend.sh",
    f"{_SHARED}/tests/run_phase9_tests.sh",
)
_PORTS = {
    str(PortConfig.model_fields[name].default) for name in ("backend", "frontend", "redis", "npu", "ollama", "vnc")
}
_STATED = re.compile(rf"(?<!\d)(?:{'|'.join(sorted(_PORTS))})(?!\d)")


def _text(rel: str) -> str:
    return (_ROOT / rel).read_text(encoding="utf-8")


def _stated_ports(text: str) -> list[str]:
    """Lines that write one of the shared ports as a number, a ``:-`` fallback included."""
    return [line.strip() for line in text.splitlines() if _STATED.search(line)]


@pytest.mark.parametrize("rel", _SCRIPTS)
def test_the_script_loads_the_settings_and_states_no_port(rel: str) -> None:
    text = _text(rel)
    assert re.search(r"^source \S*ssot-config\.sh", text, re.MULTILINE), "the ports would be empty"
    assert _stated_ports(text) == []


def test_a_stated_port_is_reported() -> None:
    """Control: the forms the scripts used before."""
    assert len(_PORTS) == 6
    before = 'pkill -f "vite.*5173"\ncurl "http://$VM:5173/api"\n--port ${AUTOBOT_FRONTEND_PORT:-5173}\n'
    assert len(_stated_ports(before)) == 3
    assert _stated_ports('curl "http://$VM:${AUTOBOT_FRONTEND_PORT}/api"\nid=15173\n') == []


def test_the_library_sets_every_port_the_scripts_read() -> None:
    read = {name for rel in _SCRIPTS for name in re.findall(r"\$\{?(AUTOBOT_\w+_PORT)\b", _text(rel))}
    defined = set(re.findall(r'^: "\$\{(AUTOBOT_\w+_PORT):=', _text(_LIB), re.MULTILINE))
    assert read, "read no port variable -- the scan is broken"
    assert read - defined == set()


def _quoted_heredocs(text: str) -> list[str]:
    """Bodies the shell does not expand before they are sent."""
    return re.findall(r"<< 'EOF'\n(.*?)^EOF$", text, re.MULTILINE | re.DOTALL)


@pytest.mark.parametrize("rel", [rel for rel in _SCRIPTS if "/bulletproof-frontend/" in rel])
def test_no_quoted_remote_block_reads_a_local_port_variable(rel: str) -> None:
    """The remote shell has no ``AUTOBOT_*`` variable: a quoted block has to be given the port."""
    blocks = _quoted_heredocs(_text(rel))
    assert [body for body in blocks if re.search(r"AUTOBOT_\w+_PORT", body)] == []


def test_a_quoted_block_with_a_local_variable_is_seen() -> None:
    """Control for the scan above."""
    assert _quoted_heredocs("ssh vm << 'EOF'\n  echo ${AUTOBOT_FRONTEND_PORT}\nEOF\n") != []


def test_the_novnc_unit_listens_on_the_port_the_script_prints() -> None:
    infra = f"{_SHARED}/scripts/infrastructure"
    unit = _text(f"{infra}/browser-vnc-websockify.service")
    pattern = r"0\.0\.0\.0:[0-9]*"
    assert len(re.findall(pattern, unit)) == 1
    assert f"sed -i 's|{pattern}|0.0.0.0:${{AUTOBOT_VNC_PORT}}|'" in _text(f"{infra}/deploy_browser_vnc_services.sh")


def test_the_installer_fills_in_the_backend_address() -> None:
    """The nginx config is a quoted heredoc, so a shell variable inside it would reach nginx as text."""
    text = _text(_INSTALL_SLM)
    (config,) = re.findall(r"^    sed (.*?) > \"\$NGINX_CONF\" << 'EOF'\n(.*?)^EOF$", text, re.MULTILINE | re.DOTALL)
    command, body = config
    assert command == '"s|__BACKEND__|${DEV_HOST}:${AUTOBOT_BACKEND_PORT}|"'
    assert body.count("proxy_pass http://__BACKEND__/") == 2
    assert "${" not in body
