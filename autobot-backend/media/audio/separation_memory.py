# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stop speaker separation before clustering runs the host out of memory (#23731).

The library compares every speaker sample with every other one, so clustering memory grows with the square of
their number. A process the kernel kills for that never reaches the fallback that stores a transcript without
speakers. The samples can be counted from the segmentation result, before any of that memory is taken. A run
refused here, or one that runs out of memory, is separated in windows instead (#23944).
"""

import errno
from pathlib import Path
from typing import Any

import numpy as np

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from media.audio.cpu_fallback import is_out_of_memory
from media.audio.diarization_loader import REASON_MEMORY, SeparationError

logger = get_logger(__name__)

#: The library clusters a (chunk, speaker) pair only if that speaker is alone in this share of the chunk's frames.
_MIN_ACTIVE_RATIO = 0.2
#: Condensed float64 distances are 4 bytes per pair of samples, and the linkage works on a copy of them.
_BYTES_PER_SAMPLE_PAIR = 8
_CHUNK_BLOCK = 1000
_CGROUP_ROOT = Path("/sys/fs/cgroup")
_CGROUP_MEMBERSHIP = Path("/proc/self/cgroup")


def clustering_sample_count(segmentations: "np.ndarray") -> int:
    """How many samples clustering will compare, from ``(chunks, frames, speakers)`` segmentations."""
    if segmentations.ndim != 3:
        raise ValueError(f"segmentations have {segmentations.ndim} dimensions, not 3")
    needed = _MIN_ACTIVE_RATIO * segmentations.shape[1]
    count = 0
    for first in range(0, segmentations.shape[0], _CHUNK_BLOCK):
        active = segmentations[first : first + _CHUNK_BLOCK] > 0.5
        alone = active & (active.sum(axis=2, keepdims=True) == 1)
        count += int((alone.sum(axis=1) >= needed).sum())
    return count


def clustering_peak_bytes(samples: int) -> int:
    return _BYTES_PER_SAMPLE_PAIR * samples * samples


def _cgroup_headroom(directory: Path) -> int | None:
    """What *directory*'s memory limit leaves, inactive file cache counted as free; None with no limit."""
    try:
        limit = (directory / "memory.max").read_text(encoding="utf-8").strip()
        if limit == "max":
            return None
        used = int((directory / "memory.current").read_text(encoding="utf-8"))
        stat = (directory / "memory.stat").read_text(encoding="utf-8")
        cache = dict(line.split() for line in stat.splitlines()).get("inactive_file", 0)
        return max(0, int(limit) - max(0, used - int(cache)))
    except (OSError, ValueError):
        return None


def cgroup_headroom_bytes(root: Path = _CGROUP_ROOT, membership: Path = _CGROUP_MEMBERSHIP) -> int | None:
    """The least left by this process's cgroup v2 group or any group above it; None with no limit."""
    try:
        lines = membership.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    own = next((line[3:] for line in lines if line.startswith("0::")), None)
    if own is None:
        return None
    parts = [part for part in own.split("/") if part and part != ".."]
    headrooms = [_cgroup_headroom(root.joinpath(*parts[:depth])) for depth in range(len(parts) + 1)]
    return min((value for value in headrooms if value is not None), default=None)


def available_memory_bytes() -> int:
    """Host memory this process can still take: the machine's, or less under a cgroup limit."""
    import psutil

    available = int(psutil.virtual_memory().available)
    limited = cgroup_headroom_bytes()
    return available if limited is None else min(available, limited)


def lacked_memory(exc: BaseException) -> bool:
    """True for a run that was refused or failed for lack of memory, on the card or on the host."""
    if isinstance(exc, SeparationError):
        return exc.reason == REASON_MEMORY
    if isinstance(exc, MemoryError) or is_out_of_memory(exc):
        return True
    if isinstance(exc, OSError):
        return exc.errno == errno.ENOMEM  # a mapping or a thread that could not be had
    # torch on the host, and C++ code under it
    return isinstance(exc, RuntimeError) and any(m in str(exc) for m in ("can't allocate memory", "std::bad_alloc"))


def require_clustering_memory(samples: int) -> None:
    """Raise :class:`SeparationError` when clustering *samples* needs more than the share of memory allowed."""
    needed = clustering_peak_bytes(samples)
    allowed = int(available_memory_bytes() * env("AUTOBOT_TRANSCRIBER_SEPARATION_MEMORY_SHARE"))
    if needed > allowed:
        raise SeparationError(
            REASON_MEMORY,
            f"Separating the speakers needs about {needed // 2**20} MB and {allowed // 2**20} MB may be used",
        )


def separation_memory_hook(step_name: str, artifact: Any, file: Any = None, total=None, completed=None) -> None:
    """The pipeline's ``hook``: on the finished segmentation, refuse a run that would not fit in memory."""
    if step_name != "segmentation" or total is not None:  # a call with a total only reports progress
        return
    try:
        samples = clustering_sample_count(np.asarray(artifact.data))
    except (AttributeError, TypeError, ValueError) as exc:
        logger.warning("Segmentation result not understood; memory not checked: %s", type(exc).__name__)
        return
    require_clustering_memory(samples)
