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
import resource
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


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
    external_cpu_seconds: int = 3600  # over an external server's whole life, unlike a worker's per request


#: The longest line, request or reply, either end of a worker's pipe takes. The filesystem bridge's largest file
#: is 10 MiB and JSON can spend six bytes on one of its bytes; the rest is room for the envelope.
RPC_LINE_LIMIT_BYTES = 6 * 10 * 1024 * 1024 + 1024 * 1024
#: JSON-RPC error code of a reply that replaces a result over that limit: the tool ran, its result is lost.
RESULT_TOO_LARGE_CODE = -32002
# An external server's process cap: never under the floor, else what its user runs at spawn plus the headroom.
_NPROC_FLOOR = 64
_NPROC_HEADROOM = 256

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
        external_cpu_seconds=env_int(
            f"MCP_BRIDGE_EXTERNAL_CPU_LIMIT_{upper}",
            env_int("MCP_BRIDGE_EXTERNAL_CPU_LIMIT", 3600),
        ),
    )


def all_policies(bridges: List[str]) -> Dict[str, BridgePolicy]:
    """Return policies for a list of bridge names."""
    return {b: policy_for(b) for b in bridges}


def _user_task_count(proc_root: str = "/proc") -> int | None:
    """Processes and threads of this process's real user that *proc_root* shows; None when none can be read."""
    uid, total = os.getuid(), 0
    try:
        pids = [name for name in os.listdir(proc_root) if name.isdigit()]
    except OSError:
        return None
    for pid in pids:
        try:
            with open(os.path.join(proc_root, pid, "status"), encoding="utf-8", errors="replace") as status:
                fields = dict(line.split(":", 1) for line in status if line.startswith(("Uid:", "Threads:")))
            if int(fields["Uid"].split()[0]) == uid:
                total += int(fields["Threads"])
        except (OSError, KeyError, ValueError, IndexError):
            continue  # the process ended while being read
    return total or None


def external_nproc_limit(proc_root: str = "/proc") -> int:
    """RLIMIT_NPROC for an external MCP server's command. Call it in the parent: it reads ``/proc`` and may log.

    RLIMIT_NPROC does **not** count a process's children. It counts every process and thread of the real user,
    and a fork or a new thread fails once that total reaches the limit, so the cap is what the user runs now
    plus a fixed headroom, and never under 64. ``/proc`` can show less than the kernel counts (the same user
    in another PID namespace, such as a container without a user namespace). 64 when nothing can be read.

    Our own bridge workers get no such limit for that reason: a count that falls short leaves a worker unable
    to start a thread, they run only our code, and they are already bound by memory, CPU, open files and the
    time each request may take.
    """
    running = _user_task_count(proc_root)
    if running is None:
        logger.warning("mcp_isolation: cannot count the user's processes; keeping the process cap at 64")
        return _NPROC_FLOOR
    return max(_NPROC_FLOOR, running + _NPROC_HEADROOM)


def renew_cpu_allowance(cpu_seconds: int) -> None:
    """Let this process use *cpu_seconds* more CPU from now.

    RLIMIT_CPU counts over the whole life of a process, so a worker renews it before each request: one runaway
    request is still stopped, and a long-lived healthy worker never adds up to the limit. Only the soft limit
    moves; a hard limit the system already set is respected.
    """
    if cpu_seconds <= 0:
        return
    usage = resource.getrusage(resource.RUSAGE_SELF)
    soft = int(usage.ru_utime + usage.ru_stime) + 1 + cpu_seconds
    _, hard = resource.getrlimit(resource.RLIMIT_CPU)
    if hard != resource.RLIM_INFINITY:
        soft = min(soft, hard)
    resource.setrlimit(resource.RLIMIT_CPU, (soft, hard))


def apply_rlimits(cpu_seconds: int, memory_mb: int, nofile: int, nproc: int = 0) -> None:
    """Apply RLIMIT_CPU, RLIMIT_AS, RLIMIT_NOFILE and, when asked, an RLIMIT_NPROC cap (#3229).

    *nproc* counts all processes and threads of the user, not this process's; only an external command gets
    one (:func:`external_nproc_limit`). A limit <= 0 is left unset. Nothing here reads files or logs, so it
    is safe between fork and exec.

    Call this in the process the limits should bind: self-applied at worker startup
    (services/mcp_bridge_workers/worker_entrypoint.py) or as a subprocess preexec_fn before an
    admin-configured external command is exec'd (skills/sync/mcp_transport.py's StdioTransport, #11542).
    """
    if cpu_seconds > 0:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    if memory_mb > 0:
        mem_bytes = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
    if nofile > 0:
        resource.setrlimit(resource.RLIMIT_NOFILE, (nofile, nofile))
    if nproc > 0:
        try:
            resource.setrlimit(resource.RLIMIT_NPROC, (nproc, nproc))
        except (ValueError, OSError):
            pass  # over the system's hard limit, which then applies; nothing may log after a fork
