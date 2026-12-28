# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The noVNC pin and the VNC login methods have one home each (#13148).

Both were kept in step by hand. A copy that cannot read its home is held equal to it here: Compose replaces ``${...}``
before the container sees it, and a unit file is no template.
"""

from __future__ import annotations

import re

import jinja2
import pytest
import yaml
from repo_tests._paths import repo_root

from autobot_shared.ssot_vnc import VncSettings
from tools.lint._comment_syntax import code_lines

_ROOT = repo_root()
_ROLE = "autobot-slm-backend/ansible/roles/vnc/defaults/main.yml"
_COMPOSE = "autobot-infrastructure/shared/docker/compose/docker-compose.playwright-vnc.yml"
_SCRIPTS = "autobot-infrastructure/shared/scripts"
_DEFAULT = VncSettings.model_fields["vnc_security_types"].default
#: Every file that starts a VNC server or configures one, and how the login methods stand there.
_STARTS = {
    "autobot-backend/api/vnc_manager.py": "config.misc.vnc_login_methods",
    f"{_SCRIPTS}/setup_browser_vnc.sh": "-SecurityTypes ${VNC_SECURITY_TYPES} ",
    f"{_SCRIPTS}/utilities/start-isolated-vnc.sh": "-SecurityTypes ${VNC_SECURITY_TYPES} ",
    f"{_SCRIPTS}/utilities/fix-vnc-desktop.sh": "-SecurityTypes ${VNC_SECURITY_TYPES} ",
    f"{_SCRIPTS}/infrastructure/deploy_browser_vnc_services.sh": "-SecurityTypes ${VNC_SECURITY_TYPES}|",
    "autobot-slm-backend/ansible/roles/vnc/templates/vnc-config.j2": "SecurityTypes={{ vnc_security_type }}",
    # Copies of the default.
    f"{_SCRIPTS}/infrastructure/browser-vnc.service": f"-SecurityTypes {_DEFAULT} ",
    f"{_SCRIPTS}/lib/ssot-config.sh": f': "${{AUTOBOT_VNC_SECURITY_TYPES:={_DEFAULT}}}"',
    _ROLE: f"lookup('env', 'AUTOBOT_VNC_SECURITY_TYPES') | trim | default('{_DEFAULT}', true)",
    ".env.example": f"AUTOBOT_VNC_SECURITY_TYPES={_DEFAULT}",
    "autobot_shared/env_registry_vnc.py": f'default="{_DEFAULT}"',
}


def _text(rel: str) -> str:
    return (_ROOT / rel).read_text(encoding="utf-8")


def _novnc_pins(compose: str) -> tuple[set[str], set[str]]:
    """Every noVNC version and archive checksum the Compose file names."""
    versions = re.findall(r"/v?([\d.]+)\.tar\.gz|/opt/noVNC-([\d.]+)", compose)
    return {a or b for a, b in versions}, set(re.findall(r"\b([0-9a-f]{64})\s+/tmp/novnc", compose))


def test_the_compose_file_installs_the_novnc_release_the_role_pins() -> None:
    role = _text(_ROLE)
    version = re.search(r'^novnc_version: "([\d.]+)"$', role, re.MULTILINE).group(1)
    checksum = re.search(r"^novnc_archive_sha256: ([0-9a-f]{64})$", role, re.MULTILINE).group(1)
    assert _novnc_pins(_text(_COMPOSE)) == ({version}, {checksum})


def test_a_version_left_behind_is_seen() -> None:
    old = "tags/v1.6.0.tar.gz\necho '" + "a" * 64 + "  /tmp/novnc.tar.gz'\nln -sfn /opt/noVNC-1.7.0 /opt/novnc\n"
    assert _novnc_pins(old) == ({"1.6.0", "1.7.0"}, {"a" * 64})


@pytest.mark.parametrize(("rel", "expected"), _STARTS.items(), ids=list(_STARTS))
def test_each_place_takes_the_login_methods_from_their_home(rel: str, expected: str) -> None:
    assert _text(rel).count(expected) == 1


@pytest.mark.parametrize("rel", [rel for rel, expected in _STARTS.items() if _DEFAULT not in expected])
def test_no_place_that_reads_the_home_names_a_method_itself(rel: str) -> None:
    code = "\n".join(line.text for line in code_lines(_ROOT / rel))
    assert not re.search(r"SecurityTypes[=\s\"',]+(VncAuth|TLS|X509|None|VeNCrypt)", code)


@pytest.mark.parametrize("rel", [rel for rel in _STARTS if "${VNC_SECURITY_TYPES}" in _STARTS[rel]])
def test_each_script_takes_the_checked_list_before_it_stops_or_starts_a_server(rel: str) -> None:
    code = "\n".join(line.text for line in code_lines(_ROOT / rel))
    check = code.index('VNC_SECURITY_TYPES="$(ssot_vnc_security_types)" || exit 1')
    assert check < code.index(_STARTS[rel])
    assert all(check < stop.start() for stop in re.finditer(r"-kill |pkill |systemctl stop", code))


def _role_accepts(types: str) -> bool:
    """What the role's check says to the list that would reach ``~/.vnc/config``."""
    tasks = yaml.safe_load(_text("autobot-slm-backend/ansible/roles/vnc/tasks/main.yml"))
    names = [str(task.get("name")) for task in tasks]
    check = next(i for i, name in enumerate(names) if "(#13148)" in name)
    assert check < names.index("Deploy VNC config file")
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)  # nosec B701  # evaluates conditions, renders no page
    env.tests["match"] = lambda value, pattern, ignorecase: bool(re.match(pattern, value, re.I if ignorecase else 0))
    conditions = tasks[check]["ansible.builtin.assert"]["that"]
    return all(env.compile_expression(condition)(vnc_security_type=types) for condition in conditions)


def _role_list(shared: str) -> str:
    """The list the role's own defaults make of ``AUTOBOT_VNC_SECURITY_TYPES``, without ``VNC_SECURITY_TYPE``."""
    defaults = yaml.safe_load(_text("autobot-slm-backend/ansible/roles/vnc/defaults/main.yml"))
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)  # nosec B701  # evaluates defaults, renders no page
    env.globals["lookup"] = lambda _kind, name: {"AUTOBOT_VNC_SECURITY_TYPES": shared}.get(name, "")
    common = env.from_string(defaults["vnc_shared_security_types"]).render()
    return env.from_string(defaults["vnc_security_type"]).render(vnc_shared_security_types=common)


_REFUSED = [
    "None",
    "VncAuth,None",
    "VncAuth,TLSNone",
    "VncAuth,x509none",
    "None,VncAuth",
    "TLSVnc",
    "VncAuth, TLSVnc",
    "VncAuth;id",
    "VncAuth,",
    "VncAuth,,TLSVnc",
]


@pytest.mark.parametrize("types", _REFUSED)
def test_a_list_that_asks_for_no_password_starts_no_server(types: str, monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_VNC_SECURITY_TYPES", types)
    settings = VncSettings()  # a wrong list must not keep a process from starting
    with pytest.raises(ValueError, match="AUTOBOT_VNC_SECURITY_TYPES"):
        _ = settings.vnc_login_methods
    assert not _role_accepts(types)


@pytest.mark.parametrize(
    ("given", "used"), [("TLSVnc,VncAuth", "TLSVnc,VncAuth"), (" VncAuth ", "VncAuth"), (" ", _DEFAULT)]
)
def test_a_list_with_a_password_is_taken_and_a_blank_one_is_the_default(given: str, used: str, monkeypatch) -> None:
    monkeypatch.setenv("AUTOBOT_VNC_SECURITY_TYPES", given)
    assert VncSettings().vnc_login_methods == used
    assert _role_list(given) == f"{used},X509Vnc"
    assert _role_accepts(_role_list(given))


_REPAIR = "autobot-infrastructure/shared/scripts/utilities/fix-vnc-desktop.sh"


def test_the_repair_script_keeps_the_callers_account_and_the_old_password_until_it_has_a_new_one() -> None:
    code = "\n".join(line.text for line in code_lines(_ROOT / _REPAIR))
    steps = (
        '_caller_vnc_user="${VNC_USER:-}"',  # before the library, which loads .env into the shell
        "lib/ssot-config.sh",
        'VNC_USER="${_caller_vnc_user}"',
        "for program in openssl vncpasswd",
        "systemctl stop",
        'vncpasswd -f > "${PASSWD_NEW}"',
        'mv -f "${PASSWD_NEW}"',
    )
    places = [code.find(step) for step in steps]
    assert -1 not in places and places == sorted(places), dict(zip(steps, places, strict=True))
