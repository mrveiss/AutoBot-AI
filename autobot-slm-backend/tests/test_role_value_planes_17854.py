# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A role states each value in one place: ``defaults/`` if an inventory may change it, else ``vars/`` (#17854).

Role ``vars/`` outranks group_vars and inventory, so a key that is in both files looks like a default and is
frozen. The check compares presence, not values: six of the keys found had equal values and still discarded
what the inventory set.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
jinja2 = pytest.importorskip("jinja2")

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_ROLES = _ANSIBLE / "roles"


def _keys(role: Path, plane: str) -> set[str]:
    path = role / plane / "main.yml"
    return set(yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else set()


def keys_in_both_planes(roles: Path) -> dict[str, list[str]]:
    shared = {role.name: sorted(_keys(role, "defaults") & _keys(role, "vars")) for role in roles.iterdir()}
    return {role: keys for role, keys in shared.items() if keys}


def test_no_role_states_a_key_in_both_planes() -> None:
    with_vars = {role.name for role in _ROLES.iterdir() if _keys(role, "vars")}
    assert {"frontend", "redis", "vnc"} <= with_vars, "the scan does not reach the roles"
    assert keys_in_both_planes(_ROLES) == {}


def test_a_key_in_both_planes_is_reported_even_with_equal_values(tmp_path: Path) -> None:
    for plane in ("defaults", "vars"):
        (tmp_path / "r" / plane).mkdir(parents=True)
        (tmp_path / "r" / plane / "main.yml").write_text(f"port: 1\n{plane}_only: 2\n", encoding="utf-8")
    assert keys_in_both_planes(tmp_path) == {"r": ["port"]}


def _inventory_keys(node: object) -> set[str]:
    """Every variable an inventory file sets, for a group (``vars:``) or a host (``hosts: {name: {...}}``)."""
    if not isinstance(node, dict):
        return set()
    keys = set(node.get("vars") or {})
    for name, value in node.items():
        if name == "hosts" and isinstance(value, dict):
            keys |= {key for host in value.values() for key in (host or {})}
        elif name != "vars":
            keys |= _inventory_keys(value)
    return keys


def _what_inventories_set() -> dict[str, set[str]]:
    """The tracked YAML inventories; one that the SLM generates for a run is not a file here."""
    inventory = _ANSIBLE / "inventory"
    paths = [*inventory.glob("*.yml"), _ANSIBLE / "inventory.yml"]
    files = {f"{p.parent.name}/{p.name}": _inventory_keys(yaml.safe_load(p.read_text("utf-8"))) for p in paths}
    for path in (inventory / "group_vars").glob("*.yml"):
        files[f"group_vars/{path.name}"] = set(yaml.safe_load(path.read_text("utf-8")) or {})
    return files


def discarded_settings(inventories: dict[str, set[str]], roles: Path) -> list[str]:
    """``role: key (file)`` for each key an inventory sets and the role's ``vars/`` overrides."""
    return sorted(
        f"{role.name}: {key} ({name})"
        for role in roles.iterdir()
        for name, keys in inventories.items()
        for key in keys & _keys(role, "vars")
    )


def test_no_role_discards_what_an_inventory_sets() -> None:
    """#23833: six settings, the Redis memory limit among them, had no effect."""
    inventories = _what_inventories_set()
    assert {"headless_mode", "playwright_port", "redis_memory_limit"} <= inventories["inventory/production.yml"]
    assert "redis_port" in inventories["group_vars/all.yml"], "the scan does not reach group_vars"
    assert discarded_settings(inventories, _ROLES) == []


def test_a_discarded_setting_is_reported(tmp_path: Path) -> None:
    (tmp_path / "r" / "vars").mkdir(parents=True)
    (tmp_path / "r" / "vars" / "main.yml").write_text("a: 1\nb: 2\nc: 3\n", encoding="utf-8")
    inventory = {"all": {"children": {"g": {"vars": {"a": 1, "z": 1}, "hosts": {"h": {"b": 2}, "i": None}}}}}
    assert discarded_settings({"i.yml": _inventory_keys(inventory)}, tmp_path) == ["r: a (i.yml)", "r: b (i.yml)"]


def test_the_native_redis_play_takes_the_values_from_the_role() -> None:
    """``include_vars`` outranks an inventory, so the play includes the role, whose defaults do not."""
    plays = yaml.safe_load((_ANSIBLE / "playbooks" / "deploy-native-services.yml").read_text(encoding="utf-8"))
    (tasks,) = [play["tasks"] for play in plays if play.get("hosts") == "database"]
    names = [task["name"] for task in tasks]
    role = tasks[names.index("Install the systemd drop-in of the redis role")]["ansible.builtin.include_role"]
    assert role == {"name": "redis", "tasks_from": "systemd_override", "public": True}
    assert not any("include_vars" in key for task in tasks for key in task)
    config = names.index("Configure Redis Stack")
    assert names.index("Install the systemd drop-in of the redis role") < config, "the config uses the role's values"
    assert "maxmemory {{ redis_memory_limit }}" in str(tasks[config])
    assert "{% if redis_persistence %}" in tasks[config]["copy"]["content"]
    assert {"redis_memory_limit", "redis_persistence", "redis_insight_port"} <= _keys(_ROLES / "redis", "defaults")


def test_redis_clients_follow_the_port_an_inventory_gives_the_server() -> None:
    """No role or playbook gives a client's own ``*_redis_port`` a number, and the health check asks the same port.

    Any other place that states the number is found by ``test_redis_port_one_home_23838.py``.
    """
    own = re.compile(r"^\s*\w+_redis_port: [\"']?\d+", re.MULTILINE)
    files = [*_ROLES.glob("*/defaults/main.yml"), *(_ANSIBLE / "playbooks").rglob("*.yml")]
    assert len(files) > 40, "the scan does not reach the roles"
    assert [str(p.relative_to(_ANSIBLE)) for p in files if own.search(p.read_text(encoding="utf-8"))] == []
    assert own.search("    backend_redis_port: 6379\n") and own.search('tts_redis_port: "6379"\n')
    checks = (_ANSIBLE / "playbooks/health-check.yml").read_text(encoding="utf-8")
    assert set(re.findall(r"redis-cli -h \S+ -p (\{\{.*?\}\}|\S+)", checks)) == {"{{ redis_port }}"}


def _browser_settings(node: object):
    """The ``vars`` of each ``browser`` group in an inventory."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "browser" and isinstance(value, dict) and "vars" in value:
                yield value["vars"]
            yield from _browser_settings(value)


def test_one_setting_moves_the_browser_port_everywhere() -> None:
    """The role, the backend's environment and the health check follow the inventory's ``browser_port``."""
    inventory = yaml.safe_load((_ANSIBLE / "inventory" / "production.yml").read_text(encoding="utf-8"))
    (settings,) = _browser_settings(inventory)
    role = yaml.safe_load((_ROLES / "browser/defaults/main.yml").read_text(encoding="utf-8"))
    backend = yaml.safe_load((_ROLES / "backend/defaults/main.yml").read_text(encoding="utf-8"))
    values = (settings["playwright_port"], role["playwright_port"], backend["backend_browser_port"])
    moved = 9100
    assert [jinja2.Template(str(value)).render(browser_port=moved) for value in values] == [str(moved)] * 3


def test_a_client_keeps_its_own_redis_port_and_otherwise_follows_the_server() -> None:
    worker = (_ROLES / "browser/templates/autobot-browser-worker.env.j2").read_text(encoding="utf-8")
    backend = (_ROLES / "backend/templates/backend.env.j2").read_text(encoding="utf-8")
    (worker_line,) = re.findall(r"^REDIS_PORT=.*$", worker, re.MULTILINE)
    (backend_line,) = re.findall(r"^AUTOBOT_REDIS_PORT=.*$", backend, re.MULTILINE)
    for line, own in ((worker_line, "browser_redis_port"), (backend_line, "backend_redis_port")):
        assert jinja2.Template(line).render({own: 1, "redis_port": 2}).endswith("=1")
        assert jinja2.Template(line).render(redis_port=2).endswith("=2")
    # A vars file outranks the inventory, so an operator's own value would be lost.
    shared = yaml.safe_load((_ANSIBLE / "playbooks/vars/backend-env.yml").read_text(encoding="utf-8"))
    assert "backend_redis_port" not in shared
    assert "backend_llm_endpoint" not in shared
    (redis_play,) = yaml.safe_load((_ANSIBLE / "setup-redis-stack.yml").read_text(encoding="utf-8"))
    assert "redis_port" not in redis_play["vars"]
