# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The Ansible tree states the Redis port once, and every way the SLM runs a play hands it the SSOT's (#23838)."""

from __future__ import annotations

import ast
import importlib.util
import json
import re
from pathlib import Path

import pytest

from autobot_shared.ssot_config import PortConfig, config
from tools.lint._comment_syntax import code_lines

yaml = pytest.importorskip("yaml")

_BACKEND = Path(__file__).resolve().parents[1]
_ANSIBLE = _BACKEND / "ansible"
_HOME = "inventory/group_vars/all.yml"
_PORT = str(PortConfig.model_fields["redis"].default)
_SUFFIXES = {".yml", ".yaml", ".j2", ".sh", ".ini", ".cfg", ".py"}

#: Files that may state the number besides the home: (path, the line it is on) -> why.
_ALLOWED = {
    ("playbooks/deploy-hybrid-docker.yml", "- target: 6379"): "the port inside the container, fixed by its image",
    (
        "inventory/dynamic/generate_inventory.py",
        "REDIS_PORT or AUTOBOT_REDIS_PORT: Redis server port (default: 6379)",
    ): "the docstring of the line below",
    (
        "inventory/dynamic/generate_inventory.py",
        'self.redis_port = int(os.getenv("REDIS_PORT") or os.getenv("AUTOBOT_REDIS_PORT") or "6379")',
    ): "a standalone inventory source: it reads Redis to build the inventory, before any group_vars exist",
}


def _code(rel: str, text: str) -> list[str]:
    return [line.text.strip() for line in code_lines(text, name=rel, strip_trailing=True)]


def _statements(rel: str, text: str) -> list[tuple[str, str]]:
    """Lines of *text* that state the port outside a comment."""
    number = re.compile(rf"(?<!\d){_PORT}(?!\d)")
    return [(rel, line) for line in _code(rel, text) if number.search(line)]


def _files() -> dict[str, str]:
    found = {p for p in _ANSIBLE.rglob("*") if p.is_file() and p.suffix in _SUFFIXES}
    return {p.relative_to(_ANSIBLE).as_posix(): p.read_text(encoding="utf-8") for p in sorted(found)}


def test_the_port_is_stated_once() -> None:
    files = _files()
    assert {_HOME, "deploy.sh", "utils/backup.sh", "roles/redis/defaults/main.yml"} <= set(files), "the scan is broken"
    stated = [hit for rel, text in files.items() for hit in _statements(rel, text)]
    assert [rel for rel, _ in stated if rel == _HOME] == [_HOME]
    assert {hit for hit in stated if hit[0] != _HOME} == set(_ALLOWED)


def test_nothing_else_defines_the_variable() -> None:
    """A play or role that sets ``redis_port`` again outranks, or is silently outranked by, the one home."""
    own = re.compile(r"^\s*redis_port:", re.MULTILINE)
    assert [rel for rel, text in _files().items() if rel.endswith(".yml") and own.search(text)] == [_HOME]


@pytest.mark.parametrize(
    "line",
    ["port: 6379", 'redis_port: "6379"', "redis-cli -p 6379 ping", "p: {{ redis_port | default(6379) }}", "h:6379|R"],
)
def test_each_form_of_a_second_statement_is_seen(line: str) -> None:
    assert _statements("f.yml", f"  {line}  # why\n") == [("f.yml", line)]
    assert _statements("f.yml", f"  # {line}\nport: 16379\nport: 63790\n") == []


def _portless(text: str, rel: str = "x.yml") -> list[str]:
    """``redis-cli`` commands that name no port, so they ask 6379 whatever the server listens on.

    Not a command here: a container's own client (``docker exec``), a version or presence check, a title, a path.
    """
    lines = _code(rel, text)
    other = re.compile(r"docker exec|redis-cli --version|which redis-cli|make redis-cli|^\s*(- )?(name|msg|path): ")
    found = []
    for i, line in enumerate(lines):
        if not re.search(r"redis-cli(\s|$)", line) or other.search(line):
            continue
        # a folded command (``cmd: >``) goes on below a line that holds only the program name
        command = " ".join(lines[i : i + 4]) if line.strip() == "redis-cli" else line
        if not re.search(r" -p \S|REDIS_CLI_ARGS", command):
            found.append(line.strip())
    return found


def test_every_redis_cli_command_names_the_port() -> None:
    files = _files()
    assert sum(len(re.findall(r"redis-cli .*-p ", text)) for text in files.values()) > 20, "the scan is broken"
    assert {rel: hits for rel, text in files.items() if (hits := _portless(text, rel))} == {}


@pytest.mark.parametrize(
    "command",
    [
        "cmd: redis-cli ping",
        'command: "redis-cli --rdb"',
        "      redis-cli\n      INFO replication",
        "x redis-cli -h h ping",
    ],
)
def test_a_command_without_a_port_is_seen(command: str) -> None:
    assert len(_portless(command + "\n")) == 1
    assert _portless(command.replace("redis-cli", "redis-cli -p {{ redis_port }}") + "\n") == []
    assert _portless("docker exec c redis-cli ping\nredis-cli --version\n# redis-cli ping\n") == []


def test_every_runner_uses_the_shared_environment() -> None:
    """Each module that starts ansible-playbook with its own environment takes it from ``ansible_config_env``."""
    for rel in ("services/playbook_executor.py", "services/deployment.py", "api/infrastructure.py"):
        text = (_BACKEND / rel).read_text(encoding="utf-8")
        assert re.search(r"^\s+\*\*ansible_config_env\(", text, re.MULTILINE), rel


@pytest.mark.parametrize(("given", "expected"), [("", _PORT), ("6400", "6400")])
def test_the_home_follows_the_environment(given: str, expected: str) -> None:
    jinja2 = pytest.importorskip("jinja2")
    value = yaml.safe_load((_ANSIBLE / _HOME).read_text(encoding="utf-8"))["redis_port"]
    asked: list[tuple[str, str]] = []

    def _lookup(kind: str, name: str) -> str:
        asked.append((kind, name))
        return given

    assert jinja2.Environment().from_string(value).render(lookup=_lookup) == expected
    assert asked == [("env", "AUTOBOT_REDIS_PORT")]


def _ansible_utils():
    """The module under a name of its own, whatever a conftest put under ``services``."""
    spec = importlib.util.spec_from_file_location("_real_23838", _BACKEND / "services" / "ansible_utils.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _detached_allowlist() -> tuple[str, ...]:
    tree = ast.parse((_BACKEND / "services" / "playbook_executor.py").read_text(encoding="utf-8"))
    (value,) = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "ANSIBLE_ENV_ALLOWLIST_EXACT"
    ]
    return ast.literal_eval(value)


def test_the_shared_builders_carry_the_ssot_port(monkeypatch, tmp_path) -> None:
    utils = _ansible_utils()
    monkeypatch.setattr(config.port, "redis", 6400)
    assert utils.ansible_config_env(tmp_path)["AUTOBOT_REDIS_PORT"] == "6400"
    monkeypatch.setattr(config.tls, "redis_tls_port", 6401)
    assert utils.ansible_config_env(tmp_path)["AUTOBOT_REDIS_TLS_PORT"] == "6401"
    lost = {"AUTOBOT_REDIS_PORT", "AUTOBOT_REDIS_TLS_PORT"} - set(_detached_allowlist())
    assert not lost, f"a detached self-update would lose {lost}"
    bare = utils.bare_inventory_args("node-a")
    assert json.loads(bare[bare.index("-e") + 1])["redis_port"] == 6400


def _plays_without_the_alias(plays: list[dict]) -> list[str]:
    """Plays that read ``_redis_port`` and do not define it: a play's ``vars`` do not reach the next play."""
    reads = re.compile(r"\{\{[^}]*\b_redis_port\b")
    return [play["name"] for play in plays if reads.search(str(play)) and "_redis_port" not in play.get("vars", {})]


def test_every_play_of_the_full_deployment_defines_the_alias_it_reads() -> None:
    plays = yaml.safe_load((_ANSIBLE / "playbooks" / "deploy-full.yml").read_text(encoding="utf-8"))
    assert sum("_redis_port" in play.get("vars", {}) for play in plays) == 2
    assert _plays_without_the_alias(plays) == []


def test_a_play_that_reads_the_alias_of_another_is_seen() -> None:
    task = {"debug": {"msg": "-p {{ _redis_port }}"}}
    plays = [{"name": "a", "vars": {"_redis_port": 1}, "tasks": [task]}, {"name": "b", "tasks": [task]}]
    assert _plays_without_the_alias(plays) == ["b"]
