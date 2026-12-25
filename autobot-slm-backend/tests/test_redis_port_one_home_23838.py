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
        "REDIS_PORT: Redis server port (default: 6379)",
    ): "the docstring of the line below",
    (
        "inventory/dynamic/generate_inventory.py",
        'self.redis_port = int(os.getenv("REDIS_PORT", "6379"))',
    ): "a standalone inventory source: it reads Redis to build the inventory, before any group_vars exist",
}


def _statements(rel: str, text: str) -> list[tuple[str, str]]:
    """Lines of *text* that state the port outside a comment."""
    number = re.compile(rf"(?<!\d){_PORT}(?!\d)")
    code = (re.sub(r"(^|\s)#.*", "", line).strip() for line in text.splitlines())
    return [(rel, line) for line in code if number.search(line)]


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
    assert _statements("f", f"  {line}  # why\n") == [("f", line)]
    assert _statements("f", f"  # {line}\nport: 16379\nport: 63790\n") == []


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
    """The real module: the root conftest stubs ``services.ansible_utils``."""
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


def test_every_way_the_slm_starts_ansible_carries_the_ssot_port(monkeypatch, tmp_path) -> None:
    utils = _ansible_utils()
    monkeypatch.setattr(config.port, "redis", 6400)
    assert utils.ansible_config_env(tmp_path)["AUTOBOT_REDIS_PORT"] == "6400"
    assert "AUTOBOT_REDIS_PORT" in _detached_allowlist(), "a detached self-update would lose it"
    bare = utils.bare_inventory_args("node-a")
    assert json.loads(bare[bare.index("-e") + 1])["redis_port"] == 6400
