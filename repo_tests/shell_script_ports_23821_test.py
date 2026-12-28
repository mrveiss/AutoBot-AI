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
    "autobot-slm-backend/ansible/deploy-hybrid.sh",  # #23823
)
_FRONTEND_SCRIPTS = [rel for rel in _SCRIPTS if "/bulletproof-frontend/" in rel]
_PORTS = {
    str(PortConfig.model_fields[name].default)
    for name in ("backend", "frontend", "redis", "npu", "ollama", "vnc", "vnc_server")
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
    assert len(_PORTS) == 7
    before = 'pkill -f "vite.*5173"\ncurl "http://$VM:5173/api"\n--port ${AUTOBOT_FRONTEND_PORT:-5173}\n'
    assert len(_stated_ports(before)) == 3
    assert _stated_ports('curl "http://$VM:${AUTOBOT_FRONTEND_PORT}/api"\nid=15173\n') == []


def _ports_read(text: str) -> set[str]:
    return set(re.findall(r"\$\{?(AUTOBOT_\w+_PORT)\b", text))


def _ports_set(library: str) -> set[str]:
    return set(re.findall(r'^: "\$\{(AUTOBOT_\w+_PORT):=', library, re.MULTILINE))


def test_the_library_sets_every_port_the_scripts_read() -> None:
    read = {name for rel in _SCRIPTS for name in _ports_read(_text(rel))}
    assert read, "read no port variable -- the scan is broken"
    assert read - _ports_set(_text(_LIB)) == set()


def test_a_port_the_library_does_not_set_is_reported() -> None:
    """Control: one name the library sets and one it does not."""
    library = ': "${AUTOBOT_REDIS_PORT:=1}"\n# AUTOBOT_OTHER_PORT is not set here\n'
    assert _ports_read("a $AUTOBOT_REDIS_PORT\n") - _ports_set(library) == set()
    assert _ports_read("a ${AUTOBOT_OTHER_PORT}\n") - _ports_set(library) == {"AUTOBOT_OTHER_PORT"}


def _ports_not_given(text: str) -> list[str]:
    """Port variables that a quoted remote block reads and neither its command line nor the block sets."""
    missing = []
    for command, _, body in re.findall(r"^([^\n]*)<<-?\s*'(\w+)'\n(.*?)^\s*\2$", text, re.MULTILINE | re.DOTALL):
        for name in re.findall(r"\$\{?(\w*_PORT)\b", body):
            in_block = rf"^\s*(?:export\s+)?{name}="
            before_shell = rf"[\s\"']{name}=\S.*\bbash\b"  # ssh host "NAME=value bash -s"
            if not (re.search(in_block, body, re.MULTILINE) or re.search(before_shell, command)):
                missing.append(name)
    return missing


@pytest.mark.parametrize("rel", _FRONTEND_SCRIPTS)
def test_a_quoted_remote_block_is_given_its_ports(rel: str) -> None:
    """The local shell does not expand such a block, and the remote one has none of these variables."""
    assert _ports_not_given(_text(rel)) == []


def test_a_quoted_block_without_its_port_is_reported() -> None:
    """Control: a local variable, and a block whose command line lost the assignment."""
    assert _ports_not_given("ssh vm << 'EOF'\n  echo ${AUTOBOT_FRONTEND_PORT}\nEOF\n") == ["AUTOBOT_FRONTEND_PORT"]
    assert _ports_not_given("ssh vm <<'END'\n  echo $FRONTEND_PORT\nEND\n") == ["FRONTEND_PORT"]
    block = ' bash -s" << \'EOF\'\n  pkill -f "vite.*${STAGING_PORT}"\nEOF\n'
    assert _ports_not_given('ssh vm "' + block) == ["STAGING_PORT"]
    printed = "ssh vm bash << 'EOF'\n  printf 'STAGING_PORT=%s' \"$STAGING_PORT\"\nEOF\n"
    assert _ports_not_given(printed) == ["STAGING_PORT"], "printed text is not an assignment"
    given = 'ssh vm "STAGING_PORT=$((AUTOBOT_FRONTEND_PORT + 1))' + block
    assert _ports_not_given(given) == []
    assert _ports_not_given('ssh vm "' + block + given) == ["STAGING_PORT"], "only the last block is read"


@pytest.mark.parametrize("rel", _FRONTEND_SCRIPTS)
def test_the_staging_port_follows_the_frontend_port(rel: str) -> None:
    default = PortConfig.model_fields["frontend"].default + 1
    assert re.findall(rf"(?<!\d){default}(?!\d)", _text(rel)) == []


def _port_is_set_before_install(script: str, unit: str, pattern: str, configured: str) -> bool:
    rewrite = script.find(f"sed -i 's|{pattern}|{configured}|' /tmp/{unit}")
    return 0 <= rewrite < script.find(f"sudo mv /tmp/{unit}")


@pytest.mark.parametrize(
    ("unit", "pattern", "configured"),
    [
        ("browser-vnc.service", r"-rfbport [0-9]*", "-rfbport ${AUTOBOT_VNC_SERVER_PORT}"),
        ("browser-vnc-websockify.service", r"0\.0\.0\.0:[0-9]*", "0.0.0.0:${AUTOBOT_VNC_PORT}"),
        ("browser-vnc-websockify.service", r"localhost:[0-9]*", "localhost:${AUTOBOT_VNC_SERVER_PORT}"),
    ],
)
def test_the_installed_vnc_units_use_the_ports_the_script_prints(unit: str, pattern: str, configured: str) -> None:
    infra = f"{_SHARED}/scripts/infrastructure"
    assert len(re.findall(pattern, _text(f"{infra}/{unit}"))) == 1
    script = _text(f"{infra}/deploy_browser_vnc_services.sh")
    assert _port_is_set_before_install(
        script, unit, pattern, configured
    ), "the unit is installed before its port is set"


def test_a_unit_rewritten_after_its_installation_is_reported() -> None:
    """Control: the same two commands in both orders, and the rewrite left out."""
    rewrite, install = "sed -i 's|a|b|' /tmp/x.service\n", "sudo mv /tmp/x.service /etc/systemd/system/\n"
    assert _port_is_set_before_install(rewrite + install, "x.service", "a", "b")
    assert not _port_is_set_before_install(install + rewrite, "x.service", "a", "b")
    assert not _port_is_set_before_install(install, "x.service", "a", "b")


def _backend_address_faults(text: str) -> list[str]:
    """What keeps the backend's address out of the nginx config the installer writes."""
    (config,) = re.findall(r"^    sed (.*?) > \"\$NGINX_CONF\" << 'EOF'\n(.*?)^EOF$", text, re.MULTILINE | re.DOTALL)
    command, body = config
    faults = [] if command == '"s|__BACKEND__|${DEV_HOST}:${AUTOBOT_BACKEND_PORT}|"' else ["not substituted"]
    faults += [] if body.count("proxy_pass http://__BACKEND__/") == 2 else ["not two proxied paths"]
    return faults + (["a shell variable reaches nginx as text"] if "${" in body else [])


def test_the_installer_fills_in_the_backend_address() -> None:
    """The nginx config is a quoted heredoc, so a shell variable inside it would reach nginx as text."""
    assert _backend_address_faults(_text(_INSTALL_SLM)) == []


def test_an_address_left_in_the_nginx_config_is_reported() -> None:
    """Control: the old form, and a config whose substitution names another placeholder."""
    good = """    sed "s|__BACKEND__|${DEV_HOST}:${AUTOBOT_BACKEND_PORT}|" > "$NGINX_CONF" << 'EOF'
proxy_pass http://__BACKEND__/api/;
proxy_pass http://__BACKEND__/ws/;
EOF
"""
    assert _backend_address_faults(good) == []
    old = good.replace("http://__BACKEND__/ws/", "http://${DEV_HOST}/ws/")
    assert _backend_address_faults(old) == ["not two proxied paths", "a shell variable reaches nginx as text"]
    assert _backend_address_faults(good.replace("s|__BACKEND__|", "s|__OTHER__|")) == ["not substituted"]
