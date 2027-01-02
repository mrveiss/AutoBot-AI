# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The MCP tracker reads each port and host from the SSOT's ``AUTOBOT_*`` name first (#19489, #19800).

``network.ts`` read bare names (``BACKEND_PORT``, ``BROWSER_SERVICE_PORT``, ...), so an operator
overriding a port the canonical way (``PortConfig``'s alias) changed nothing in the tracker. Each
port now reads ``port(canonical, legacy, fallback)``; the canonical name must equal the alias of
its ``PortConfig`` field. Literal defaults stay held by their existing pins. Hosts read
``host(canonical, legacy)`` the same way, against the ``VMConfig`` aliases.
"""

from __future__ import annotations

import ast
import re

from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache

_NETWORK_TS = "autobot-infrastructure/shared/mcp/tools/mcp-autobot-tracker/src/constants/network.ts"
_SSOT = "autobot_shared/ssot_config.py"
#: network.ts key -> the PortConfig field it mirrors.
FIELDS = {
    "BACKEND_PORT": "backend",
    "FRONTEND_PORT": "frontend",
    "REDIS_PORT": "redis",
    "OLLAMA_PORT": "ollama",
    "VNC_PORT": "vnc",
    "BROWSER_SERVICE_PORT": "browser",
    "AI_STACK_PORT": "aistack",
    "NPU_WORKER_PORT": "npu",
    "NPU_WORKER_WINDOWS_PORT": "npu_windows",
}
#: network.ts key -> the VMConfig field it mirrors.
HOST_FIELDS = {
    "MAIN_MACHINE_IP": "main",
    "FRONTEND_VM_IP": "frontend",
    "NPU_WORKER_VM_IP": "npu",
    "REDIS_VM_IP": "redis",
    "AI_STACK_VM_IP": "aistack",
    "BROWSER_VM_IP": "browser",
}
#: The loopback constant is a literal, not an override.
_NOT_AN_OVERRIDE = frozenset({"LOCALHOST_IP"})
#: PortConfig fields not yet on this tree, each with what adds them. Stale-checked.
PENDING_FIELDS: dict[str, str] = {}
_PORT_CALL = re.compile(r"^\s*(\w+_PORT): port\('(\w+)', '(\w+)', '(\d+)'\)", re.M)
_ANY_PORT_KEY = re.compile(r"^\s*(\w+_PORT): ", re.M)


_HOST_CALL = re.compile(r"^\s*(\w+_IP): host\('(\w+)', '(\w+)'\)", re.M)
_ANY_HOST_KEY = re.compile(r"^\s*(\w+_IP): ", re.M)


def field_aliases(class_name: str) -> dict[str, str]:
    """Field of the SSOT class *class_name* -> its env alias."""
    tree = parse_cache.parse((repo_root() / _SSOT).read_text(encoding="utf-8"))
    cls = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == class_name)
    out = {}
    for node in cls.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Call):
            alias = next((k.value.value for k in node.value.keywords if k.arg == "alias"), None)
            if alias:
                out[node.target.id] = alias
    return out


def _constants_block(text: str) -> str:
    """The ``NetworkConstants = { ... }`` object only, so another ``*_PORT:`` line elsewhere is not read."""
    start = text.find("export const NetworkConstants = {")
    return text[start : text.find("} as const", start)] if start >= 0 else text


def mismatches(text: str, aliases: dict[str, str]) -> list[str]:
    """Each tracker port whose canonical name is not its PortConfig alias, or that skips ``port()``."""
    block = _constants_block(text)
    found = _PORT_CALL.findall(block)
    calls = {key: canonical for key, canonical, _legacy, _default in found}
    out = [f"{key}: not read through port()" for key in _ANY_PORT_KEY.findall(block) if key not in calls]
    out += [f"{key}: legacy fallback is {legacy}, not {key}" for key, _c, legacy, _d in found if legacy != key]
    for key, canonical in calls.items():
        field = FIELDS.get(key)
        if field is None:
            out.append(f"{key}: no PortConfig field mapped")
        elif field in aliases and canonical != aliases[field]:
            out.append(f"{key}: reads {canonical}, PortConfig.{field} is {aliases[field]}")
    return out


def host_mismatches(text: str, aliases: dict[str, str]) -> list[str]:
    """Each tracker host whose canonical name is not its VMConfig alias, or that skips ``host()``."""
    block = _constants_block(text)
    found = _HOST_CALL.findall(block)
    read = {key for key, _canonical, _legacy in found} | _NOT_AN_OVERRIDE
    out = [f"{key}: not read through host()" for key in _ANY_HOST_KEY.findall(block) if key not in read]
    for key, canonical, legacy in found:
        if legacy != key:
            out.append(f"{key}: legacy fallback is {legacy}, not {key}")
        field = HOST_FIELDS.get(key)
        if field is None:
            out.append(f"{key}: no VMConfig field mapped")
        elif canonical != aliases.get(field):
            out.append(f"{key}: reads {canonical}, VMConfig.{field} is {aliases.get(field)}")
    return out


def test_every_tracker_host_reads_its_vmconfig_alias_first() -> None:
    text = (repo_root() / _NETWORK_TS).read_text(encoding="utf-8")
    assert {key for key, _c, _l in _HOST_CALL.findall(text)} == set(HOST_FIELDS), "a tracker host is gone"
    assert host_mismatches(text, field_aliases("VMConfig")) == []


def test_a_bare_or_wrong_host_name_is_caught() -> None:
    aliases = {"main": "AUTOBOT_BACKEND_HOST"}
    text = "  MAIN_MACHINE_IP: process.env.MAIN_MACHINE_IP || '',\n"
    assert host_mismatches(text, aliases) == ["MAIN_MACHINE_IP: not read through host()"]
    text = "  MAIN_MACHINE_IP: host('AUTOBOT_MAIN_HOST', 'MAIN_MACHINE_IP'),\n"
    expected = "MAIN_MACHINE_IP: reads AUTOBOT_MAIN_HOST, VMConfig.main is AUTOBOT_BACKEND_HOST"
    assert host_mismatches(text, aliases) == [expected]
    text = "  MAIN_MACHINE_IP: host('AUTOBOT_BACKEND_HOST', 'MAIN_HOST'),\n"
    assert host_mismatches(text, aliases) == ["MAIN_MACHINE_IP: legacy fallback is MAIN_HOST, not MAIN_MACHINE_IP"]
    text = "  MAIN_MACHINE_IP: host('AUTOBOT_BACKEND_HOST', 'MAIN_MACHINE_IP'),\n  LOCALHOST_IP: 'x',\n"
    assert host_mismatches(text, aliases) == []


def test_every_tracker_port_reads_its_portconfig_alias_first() -> None:
    text = (repo_root() / _NETWORK_TS).read_text(encoding="utf-8")
    assert len(_PORT_CALL.findall(text)) >= 9, "network.ts no longer reads its ports through port()"
    assert mismatches(text, field_aliases("PortConfig")) == []


def test_every_mapped_field_exists_or_is_pending() -> None:
    aliases = field_aliases("PortConfig")
    missing = sorted(f for f in FIELDS.values() if f not in aliases and f not in PENDING_FIELDS)
    stale = sorted(f for f in PENDING_FIELDS if f in aliases)
    assert missing == [], f"no PortConfig field: {missing}"
    assert stale == [], f"PortConfig now has {stale}; delete it from PENDING_FIELDS"


def test_a_bare_or_wrong_name_is_caught() -> None:
    aliases = {"backend": "AUTOBOT_BACKEND_PORT"}
    text = "  BACKEND_PORT: parseInt(process.env.BACKEND_PORT || '8001'),\n"
    assert mismatches(text, aliases) == ["BACKEND_PORT: not read through port()"]
    text = "  BACKEND_PORT: port('BACKEND_PORT', 'BACKEND_PORT', '8001'),\n"
    assert mismatches(text, aliases) == ["BACKEND_PORT: reads BACKEND_PORT, PortConfig.backend is AUTOBOT_BACKEND_PORT"]
    text = "  BACKEND_PORT: port('AUTOBOT_BACKEND_PORT', 'WRONG', '8001'),\n"
    assert mismatches(text, aliases) == ["BACKEND_PORT: legacy fallback is WRONG, not BACKEND_PORT"]
