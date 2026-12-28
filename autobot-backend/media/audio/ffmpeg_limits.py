# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How every ffmpeg and ffprobe that reads an uploaded file is started: a limited process of its own (#13615).

It gets a private empty directory, a small environment, limits on CPU time, address space and the size of a file it
writes, and, where the host lets an unprivileged process make one, a network namespace with no network. The limits
on CPU and output grow with the input, so they do not cap the length of a recording (#23731).

This is not a file system sandbox: the process reads and writes what the service user can.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import subprocess  # nosec B404  # fixed argv, no shell
import tempfile
from typing import AsyncIterator

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from utils.bounded_subprocess import child_env

logger = get_logger(__name__)

#: Return codes of a process the kernel ended at one of the limits.
_LIMIT_SIGNALS = frozenset(-int(getattr(signal, name, 0)) for name in ("SIGXCPU", "SIGXFSZ", "SIGKILL")) - {0}
_network_prefix: list[str] | None = None


def ended_at_a_limit(returncode: int | None) -> bool:
    return returncode in _LIMIT_SIGNALS


def _probe_network_prefix() -> list[str]:
    """The command that runs another without a network, or ``[]`` where this host does not allow it. BLOCKING."""
    unshare = shutil.which("unshare")
    if unshare:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            prefix = [unshare, "--map-root-user", "--net", "--"]
            if subprocess.run([*prefix, "true"], capture_output=True, timeout=10).returncode == 0:  # nosec B603
                return prefix
    log_once(
        logger,
        logging.WARNING,
        "ffmpeg-network-not-isolated",
        "This host does not let an unprivileged process drop the network: ffmpeg keeps it, and only its protocol "
        "list stops it from connecting",
    )
    return []


async def network_prefix() -> list[str]:
    global _network_prefix  # noqa: PLW0603
    if not env("AUTOBOT_FFMPEG_NETWORK_ISOLATION"):
        return []
    if _network_prefix is None:
        _network_prefix = await asyncio.to_thread(_probe_network_prefix)
    return _network_prefix


def limits_for(input_bytes: int) -> dict[str, int]:
    """``RLIMIT_*`` name -> value for reading *input_bytes*; a setting of 0 leaves that limit off."""
    cpu_base, cpu_per_mb = env("AUTOBOT_FFMPEG_CPU_SECONDS_BASE"), env("AUTOBOT_FFMPEG_CPU_SECONDS_PER_MB")
    output_base, per_byte = env("AUTOBOT_FFMPEG_OUTPUT_BYTES_BASE"), env("AUTOBOT_FFMPEG_OUTPUT_PER_INPUT_BYTE")
    limits = {
        "RLIMIT_CPU": cpu_base + cpu_per_mb * (input_bytes // 2**20) if cpu_base else 0,
        "RLIMIT_AS": env("AUTOBOT_FFMPEG_MEMORY_MB") * 2**20,
        "RLIMIT_FSIZE": output_base + per_byte * input_bytes if output_base else 0,
    }
    return {name: value for name, value in limits.items() if value > 0}


def _apply_limits(pid: object, input_bytes: int) -> None:
    """Set the limits on the running process *pid*, from outside: nothing runs between fork and exec."""
    if not isinstance(pid, int):
        return
    try:
        import resource

        resource.prlimit(pid, resource.RLIMIT_CORE, (0, 0))  # a core dump would hold the recording
        for name, value in limits_for(input_bytes).items():
            # soft = hard: at a soft CPU limit ffmpeg would catch the signal and end a truncated output tidily
            resource.prlimit(pid, getattr(resource, name), (value, value))
    except ProcessLookupError:
        return  # it has already ended
    except (ImportError, AttributeError, OSError, ValueError) as exc:
        log_once(
            logger,
            logging.ERROR,
            "ffmpeg-limits-not-applied",
            "The resource limits of ffmpeg could not be set on this host: %s",
            type(exc).__name__,
        )


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


@contextlib.asynccontextmanager
async def limited_process(
    command: list[str], input_path: str, *, stdout: int, stderr: int
) -> AsyncIterator[asyncio.subprocess.Process]:
    """Start *command*, which reads *input_path*, under the limits. Paths in it must be absolute."""
    prefix = await network_prefix()
    with tempfile.TemporaryDirectory(prefix="ffmpeg-run-") as own_dir:
        process = await asyncio.create_subprocess_exec(
            *prefix, *command, stdout=stdout, stderr=stderr, cwd=own_dir, env={**child_env(own_dir), "TMPDIR": own_dir}
        )
        _apply_limits(process.pid, _size(input_path))
        yield process
