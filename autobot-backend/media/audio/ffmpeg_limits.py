# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How every ffmpeg and ffprobe that reads an uploaded file is started: a limited process of its own (#13615).

It gets a private empty directory, a small environment, limits on CPU time, address space and the size of a file it
writes, and, where the host lets an unprivileged process make one, a network namespace with no network. The limits are
set by the ``prlimit`` program before ffmpeg starts; a host without it sets them just after the start, and one without
either (macOS, Windows) runs ffmpeg without them and logs that. On Linux, where neither works, the file is refused.

There is no limit on total wall-clock time: a recording may be of any length (#23731), so what stops a stuck decoder is
the no-progress limit of ``ffmpeg_service``. The CPU and output limits grow with the input for the same reason.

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
import sys
import tempfile
from typing import AsyncIterator

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.subprocess_reap import kill_and_reap
from media.audio.disk_reserve import DecodingLimitError
from utils.bounded_subprocess import child_env

logger = get_logger(__name__)

_network_prefix: list[str] | None = None
#: Linux can set the limits, so there a file is not decoded without them. macOS and Windows cannot, and say so.
_LIMITS_REQUIRED = sys.platform.startswith("linux")
#: Variables a decoder built outside the system paths may need, on top of what every child gets.
_EXTRA_ENVIRONMENT = ("LD_LIBRARY_PATH",)


def limit_failure(returncode: int | None) -> DecodingLimitError | None:
    """The error for a process the kernel ended at a limit, or stopped outright; None for any other ending."""
    if returncode in (-getattr(signal, "SIGXCPU", 0), -getattr(signal, "SIGXFSZ", 0)) and returncode:
        return DecodingLimitError()
    if returncode and returncode == -getattr(signal, "SIGKILL", 0):
        return DecodingLimitError(
            "The decoder was stopped before it finished: it reached its CPU time limit, or memory ran short."
        )
    return None


def _probe_network_prefix() -> list[str]:
    """The command that runs another without a network, or ``[]`` where this host does not allow it. BLOCKING."""
    unshare = shutil.which("unshare")
    if unshare:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            prefix = [unshare, "--map-root-user", "--net", "--"]
            # Fixed argv, no shell.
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


def _enforceable(input_bytes: int) -> dict[str, int]:
    """:func:`limits_for` with no core dump (it would hold the recording), each within this process's hard limit."""
    wanted = {"RLIMIT_CORE": 0, **limits_for(input_bytes)}
    try:
        import resource
    except ImportError:
        return wanted
    for name, value in wanted.items():
        hard = resource.getrlimit(getattr(resource, name))[1]
        if hard != resource.RLIM_INFINITY:
            wanted[name] = min(value, hard)
    return wanted


def _limit_prefix(input_bytes: int) -> list[str] | None:
    """The command that runs another under the limits, or None where the ``prlimit`` program is missing.

    Each limit is set soft and hard alike: at a soft CPU limit ffmpeg would catch the signal and end a truncated
    output tidily.
    """
    program = shutil.which("prlimit")
    if not program:
        return None
    options = [f"--{name.removeprefix('RLIMIT_').lower()}={value}" for name, value in _enforceable(input_bytes).items()]
    return [program, *options, "--"]


def _limit_after_start(pid: object, input_bytes: int) -> bool:
    """The fallback: set the limits on the process *pid* once it runs. False, logged as an error, when it failed."""
    try:
        import resource

        for name, value in _enforceable(input_bytes).items():
            resource.prlimit(pid, getattr(resource, name), (value, value))
    except ProcessLookupError:
        return True  # it has already ended
    except (ImportError, AttributeError, OSError, TypeError, ValueError) as exc:
        log_once(
            logger,
            logging.ERROR,
            "ffmpeg-limits-not-applied",
            "The resource limits of ffmpeg cannot be set on this host: %s",
            type(exc).__name__,
        )
        return False
    log_once(
        logger,
        logging.WARNING,
        "ffmpeg-limits-late",
        "No prlimit program: the limits of ffmpeg are set just after it starts",
    )
    return True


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
    network, size = await network_prefix(), _size(input_path)
    limited = _limit_prefix(size)
    with tempfile.TemporaryDirectory(prefix="ffmpeg-run-") as own_dir:
        environment = {**child_env(own_dir, extra=_EXTRA_ENVIRONMENT), "TMPDIR": own_dir}
        process = await asyncio.create_subprocess_exec(
            *network, *(limited or []), *command, stdout=stdout, stderr=stderr, cwd=own_dir, env=environment
        )
        if limited is None and not _limit_after_start(getattr(process, "pid", None), size) and _LIMITS_REQUIRED:
            await kill_and_reap(process)
            raise DecodingLimitError("The limits a decoder runs under cannot be set here, so the file was not read.")
        yield process
