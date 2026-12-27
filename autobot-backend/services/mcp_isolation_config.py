# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Per-bridge isolation policy for MCP bridges (#3229).

Declares which bridges run in-process vs. subprocess vs. container and the
resource limits that apply to isolated ones. Pure configuration - no I/O.

Environment variables (read lazily so tests can override):

    MCP_ISOLATION_MODE              global default: inprocess | subprocess
    MCP_ISOLATION_MODE_<BRIDGE>     per-bridge override (upper-case)
    MCP_BRIDGE_CPU_LIMIT            CPU seconds per worker (RLIMIT_CPU)
    MCP_BRIDGE_MEM_LIMIT_MB         address-space cap per worker (RLIMIT_AS)
    MCP_BRIDGE_NOFILE_LIMIT         max open files per worker (RLIMIT_NOFILE)
    MCP_BRIDGE_RESTART_MAX          restarts before permanent failure
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List

from autobot_shared.env_utils import env_int


class IsolationMode(str, Enum):
    """How a bridge is executed."""

    INPROCESS = "inprocess"
    SUBPROCESS = "subprocess"
    CONTAINER = "container"


@dataclass(frozen=True)
class BridgePolicy:
    """Isolation policy for a single MCP bridge."""

    bridge: str
    mode: IsolationMode
    cpu_seconds: int
    memory_mb: int
    nofile: int
    restart_max: int


#: The longest line, request or reply, either end of a worker's pipe takes. The filesystem bridge's largest file
#: is 10 MiB and JSON can spend six bytes on one of its bytes; the rest is room for the envelope.
RPC_LINE_LIMIT_BYTES = 6 * 10 * 1024 * 1024 + 1024 * 1024

# Per-bridge risk categorisation (#3229 issue table).
_HIGH_RISK = frozenset({"filesystem_mcp", "browser_mcp", "vnc_mcp"})
_ALWAYS_INPROCESS = frozenset({"knowledge_mcp", "sequential_thinking_mcp", "structured_thinking_mcp"})


def _global_mode() -> IsolationMode:
    """Resolve global default isolation mode from env.

    Reads os.environ directly (not the cached ssot_config singleton) so
    that per-test overrides via monkeypatch/patch.dict take effect, per
    the module docstring's "read lazily so tests can override" contract.
    Issue #12443: config.mcp_isolation_mode is populated once at process
    startup and never reacts to later env changes.
    """
    raw = os.environ.get(
        "MCP_ISOLATION_MODE", ""
    ).lower()  # ssot-config-exempt: must be lazy for test overrides (#12443)
    try:
        return IsolationMode(raw)
    except ValueError:
        return IsolationMode.INPROCESS


def resolve_mode(bridge: str) -> IsolationMode:
    """Return effective isolation mode for *bridge*.

    Precedence: per-bridge env override -> always-inprocess list ->
    high-risk default (subprocess) -> global default.
    """
    override = os.environ.get(
        f"MCP_ISOLATION_MODE_{bridge.upper()}"
    )  # ssot-config-exempt: dynamic env var name (f-string)
    if override:
        try:
            return IsolationMode(override.lower())
        except ValueError:
            pass
    if bridge in _ALWAYS_INPROCESS:
        return IsolationMode.INPROCESS
    if bridge in _HIGH_RISK:
        return IsolationMode.SUBPROCESS
    return _global_mode()


def policy_for(bridge: str) -> BridgePolicy:
    """Return the full BridgePolicy for *bridge*."""
    upper = bridge.upper()
    return BridgePolicy(
        bridge=bridge,
        mode=resolve_mode(bridge),
        cpu_seconds=env_int(
            f"MCP_BRIDGE_CPU_LIMIT_{upper}",
            env_int("MCP_BRIDGE_CPU_LIMIT", 30),
        ),
        memory_mb=env_int(
            f"MCP_BRIDGE_MEM_LIMIT_MB_{upper}",
            env_int("MCP_BRIDGE_MEM_LIMIT_MB", 512),
        ),
        nofile=env_int(
            f"MCP_BRIDGE_NOFILE_LIMIT_{upper}",
            env_int("MCP_BRIDGE_NOFILE_LIMIT", 256),
        ),
        restart_max=env_int("MCP_BRIDGE_RESTART_MAX", 5),
    )


def all_policies(bridges: List[str]) -> Dict[str, BridgePolicy]:
    """Return policies for a list of bridge names."""
    return {b: policy_for(b) for b in bridges}


def apply_rlimits(cpu_seconds: int, memory_mb: int, nofile: int) -> None:
    """Apply RLIMIT_CPU, RLIMIT_AS, RLIMIT_NOFILE, and a fork-bomb NPROC cap (#3229).

    A limit <= 0 is left unset (unbounded). Call this in the process the
    limits should bind: self-applied at worker startup
    (services/mcp_bridge_workers/worker_entrypoint.py) or as a subprocess
    preexec_fn before an admin-configured external command is exec'd
    (skills/sync/mcp_transport.py's StdioTransport, #11542).
    """
    import resource

    if cpu_seconds > 0:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    if memory_mb > 0:
        mem_bytes = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
    if nofile > 0:
        resource.setrlimit(resource.RLIMIT_NOFILE, (nofile, nofile))
    try:
        resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
    except (ValueError, OSError):
        pass
