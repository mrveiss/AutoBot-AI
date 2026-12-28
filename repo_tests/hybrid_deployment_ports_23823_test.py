# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The hybrid deployment script and its playbook use the same, configured ports (#23823).

Both wrote the ports as numbers. They agreed with each other, so the default worked, and an operator's own
``AUTOBOT_REDIS_PORT`` was ignored without a message.
"""

import re

import yaml
from repo_tests._paths import repo_root

_ROOT = repo_root()
_ANSIBLE = "autobot-slm-backend/ansible"
_SCRIPT = f"{_ANSIBLE}/deploy-hybrid.sh"
_PLAYBOOK = f"{_ANSIBLE}/playbooks/deploy-hybrid-docker.yml"
_LIB = "autobot-infrastructure/shared/scripts/lib/ssot-config.sh"
#: Where a port has its value when the playbook is started without the script.
_HOMES = (f"{_ANSIBLE}/inventory/production.yml", f"{_ANSIBLE}/inventory/group_vars/all.yml")
_VNC_HOME = f"{_ANSIBLE}/roles/vnc/vars/main.yml"
#: RedisInsight has no shared setting: the script and the playbook both read the inventory's.
_FROM_INVENTORY = "redis_insight_port"
#: The port a container's own server listens on; the ``target:`` side, not a deployment's choice.
_INSIDE = ("REDISINSIGHT_PORT", "AI_SERVER_PORT", "NPU_SERVER_PORT")
_NAME = re.compile(r"\{\{ (\w+) \}\}")


def _text(rel: str) -> str:
    return (_ROOT / rel).read_text(encoding="utf-8")


def _passed(script: str) -> dict[str, str]:
    """Playbook variable -> shared setting, as the script hands them over."""
    return dict(re.findall(r'^\s+-e "(\w+)=\$\{(\w+)\}"$', script, re.MULTILINE))


def _ports(playbook: str) -> list[str]:
    """Every port the playbook publishes, opens, waits for or requests, as it is written."""
    published = re.findall(r'^\s+- "([^":]+):[^":]+"', playbook, re.MULTILINE)
    published += re.findall(r"^\s+published: (\{\{ \w+ \}\}|\S+)", playbook, re.MULTILINE)
    named = re.findall(r"^\s+- \{.*?\bport: ([^,}]+?),? ", playbook, re.MULTILINE)
    waited = re.findall(r'^\s+port: "?([^"\n]+?)"?$', playbook, re.MULTILINE)
    looped = re.findall(r'^        - "?(\{\{ \w+_port \}\}|\d+)"?', playbook, re.MULTILINE)
    given = re.findall(r"^\s+- (\w+_PORT)=(.+)$", playbook, re.MULTILINE)
    told = [port for name, port in given if name not in _INSIDE]
    return [port for port in published + named + waited + looped + told if "item" not in port]


def _name(port: str) -> str:
    match = _NAME.fullmatch(port)
    return match.group(1) if match else port


def _disagreements(script: str, playbook: str) -> list[str]:
    """Ports of the playbook that are numbers, or names the script does not hand over."""
    return sorted({_name(port) for port in _ports(playbook)} - set(_passed(script)) - {_FROM_INVENTORY})


def test_the_playbook_uses_only_ports_the_script_hands_over() -> None:
    names = {_name(port) for port in _ports(_text(_PLAYBOOK))}
    assert _disagreements(_text(_SCRIPT), _text(_PLAYBOOK)) == []
    assert names == set(_passed(_text(_SCRIPT))) | {_FROM_INVENTORY}, "a port is handed over unused"


def test_a_disagreement_is_reported() -> None:
    """Control: a number in each place a port can stand, and a name the script does not pass."""
    script = '        -e "redis_port=${AUTOBOT_REDIS_PORT}"\n'
    assert (
        _disagreements(script, "                - target: 6379\n                  published: {{ redis_port }}\n") == []
    )
    assert _disagreements(script, '                - "6379:6379"\n') == ["6379"]
    assert _disagreements(script, "                  published: 6379\n") == ["6379"]
    assert _disagreements(script, "            - { name: 'Redis', port: '6379' }\n") == ["'6379'"]
    assert _disagreements(script, "            - { port: other_port, name: 'Other' }\n") == ["other_port"]
    assert _disagreements(script, "        port: 6379\n") == ["6379"]
    assert _disagreements(script, "                - REDIS_PORT=6379\n") == ["6379"]
    assert _disagreements(script, "                - AI_SERVER_PORT=8080\n") == []
    assert _disagreements(script, "        - 6379  # Redis\n") == ["6379"]


def test_every_setting_the_script_hands_over_exists() -> None:
    passed = _passed(_text(_SCRIPT))
    assert passed, "the script hands over no port -- the scan is broken"
    assert '"$PLAYBOOK_FILE" "${ports[@]}"' in _text(_SCRIPT)
    defined = set(re.findall(r'^: "\$\{(AUTOBOT_\w+):=', _text(_LIB), re.MULTILINE))
    assert set(passed.values()) - defined == set()


def test_the_playbook_has_every_port_without_the_script() -> None:
    names = {_name(port) for port in _ports(_text(_PLAYBOOK))}
    homes = "\n".join(_text(rel) for rel in _HOMES)
    given = {name for name in names if re.search(rf"^\s*{name}: \S", homes, re.MULTILINE)}
    assert names - given == {"vnc_rfb_port"}
    assert "vnc_rfb_port" in yaml.safe_load(_text(_VNC_HOME))
    using = [play for play in yaml.safe_load(_text(_PLAYBOOK)) if "vnc_rfb_port" in str(play["tasks"])]
    assert len(using) == 1
    assert all("../roles/vnc/vars/main.yml" in play["vars_files"] for play in using)


def test_the_script_reads_the_redisinsight_port_from_the_inventory() -> None:
    (pattern,) = re.findall(r"^REDIS_INSIGHT_PORT=\"\$\(sed -n 's/(.*?)/", _text(_SCRIPT), re.MULTILINE)
    python = pattern.replace(r"\(", "(").replace(r"\)", ")")
    assert len(re.findall(python, _text(_HOMES[0]), re.MULTILINE)) == 1


_STAGED_BUILD = f"{_ANSIBLE}/roles/_shared/tasks/build_from_staged_context.yml"
_FRONTEND_DOCKERFILE = "docker/frontend/Dockerfile"
_KEY_FILES = "*." + "key"  # an archive exclude, not a path this module reads
_NEVER_COPIED = {".env", ".env.*", "data", _KEY_FILES, ".slm_keys", ".git", "node_modules", "venv", ".worktrees"}


def _outside(sources: list[str], paths: list[str]) -> list[str]:
    """Build sources that no staged path holds."""
    return [src for src in sources if not any(f"{src}/".startswith(f"{path}/") for path in paths)]


def test_the_image_builds_stage_only_what_they_copy() -> None:
    (stage,) = yaml.safe_load(_text(_STAGED_BUILD))
    paths = stage["vars"]["build_context_paths"]
    assert _NEVER_COPIED <= set(stage["vars"]["build_context_excludes"])
    assert not {".", "./", ""} & set(paths), "the whole checkout is staged"
    (archive,) = [t for t in stage["block"] if "ansible.builtin.command" in t]
    argv = archive["ansible.builtin.command"]["argv"]
    assert "build_context_excludes" in argv and "build_context_paths" in argv
    copies = re.findall(r"^COPY (?!--)(.+) \S+$", _text(_FRONTEND_DOCKERFILE), re.MULTILINE)
    sources = [src.rstrip("/") for line in copies for src in line.split()]
    assert sources, "no COPY line read -- the scan is broken"
    assert _outside(sources, paths) == []
    assert _outside(["libs/a", "libsx", "docker/certs/x"], ["libs", "docker/apt"]) == ["libsx", "docker/certs/x"]


def test_every_image_build_goes_through_the_staged_copy() -> None:
    text = _text(_PLAYBOOK)
    assert "synchronize" not in text
    assert text.count("build_from_staged_context.yml") == 2
    assert text.count('context: "{{ build_context_dir }}"') == text.count("dockerfile: ")


def _rendered(content: str) -> dict:
    """A compose template as data: control lines dropped, each expression left as its own text."""
    plain = re.sub(r"^\s*\{%.*%\}\s*$\n", "", content, flags=re.MULTILINE)
    return yaml.safe_load(re.sub(r"\{\{ (.+?) \}\}", r"\1", plain))


def _open_ports(compose: dict) -> list[object]:
    """Published ports that name no host address."""
    ports = [
        port
        for service in compose["services"].values()
        if isinstance(service, dict)
        for port in service.get("ports", [])
    ]
    return [port for port in ports if not (isinstance(port, dict) and port.get("host_ip") == "ansible_host")]


def _browser_play() -> dict:
    (play,) = [p for p in yaml.safe_load(_text(_PLAYBOOK)) if p["hosts"] == "browser"]
    return play


def test_no_browser_port_is_published_without_a_host_address() -> None:
    play = _browser_play()
    (content,) = [t["copy"]["content"] for t in play["tasks"] if "copy" in t]
    compose = _rendered(content)
    # the API only: nothing in the container serves a VNC port
    assert [port["target"] for port in compose["services"]["browser"]["ports"]] == ["playwright_port"]
    assert _open_ports(compose) == []
    short = {"services": {"browser": {"ports": ["9:9", {"target": 1, "published": 1}]}}}
    assert len(_open_ports(short)) == 2


def test_the_play_waits_for_a_connected_browser() -> None:
    (wait,) = [t for t in _browser_play()["tasks"] if "ansible.builtin.uri" in t]
    assert "browser_health.status == 200" in wait["until"]
    assert "browser_health.json.browser_connected" in wait["until"]
    assert wait["retries"] > 0, "the wait must end when the browser never connects"
