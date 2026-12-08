# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which test was running when a watched file was last written (#22259).

"First seen after <test>" is per worker: a write by a child process, by another xdist worker, or by a thread that
outlives its test is pinned on whatever test that worker ran next. The file's own mtime is the proof that does not
depend on who noticed it. Every process records ``[start, end]`` wall-clock windows per test; the controller merges
them (workers ship them in ``workeroutput``) and names every test, on any worker, whose window contains the mtime.
No window contains it: the writer outlived its test (thread, child process) or ran in session setup or teardown.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone

# The kernel stamps mtime from a coarse clock that can lag ``time.time_ns()`` by a few ms, so a write at the very
# start of a test can carry a timestamp just before the window opened.
_SLACK_NS = 20_000_000
_MAX_NAMED = 4
WORKEROUTPUT_KEY = "data_tree_windows"


def worker_id(config) -> str:
    """The xdist worker id (``gw0``...), or ``main`` outside xdist and on the controller."""
    return getattr(config, "workerinput", {}).get("workerid", "main")


def record_window(windows: list, nodeid: str, worker: str, start_ns: int) -> None:
    """Append one finished test window (``time.time_ns`` clock, the clock mtimes are compared against)."""
    windows.append([nodeid, worker, start_ns, time.time_ns()])


def containing(windows, mtime_ns: int) -> list[str]:
    """``nodeid [worker]`` for every window holding ``mtime_ns``, across all workers."""
    return [f"{n} [{w}]" for n, w, start, end in windows if start - _SLACK_NS <= mtime_ns <= end + _SLACK_NS]


def preceding(windows, mtime_ns: int) -> str | None:
    """``nodeid [worker]`` of the window that ended last before ``mtime_ns`` (a hint for a lingering writer)."""
    before = [w for w in windows if w[3] < mtime_ns]
    if not before:
        return None
    nodeid, worker, _, end = max(before, key=lambda w: w[3])
    return f"{nodeid} [{worker}] ended {(mtime_ns - end) / 1e9:.3f}s earlier"


def _iso(mtime_ns: int) -> str:
    return datetime.fromtimestamp(mtime_ns / 1e9, tz=timezone.utc).strftime("%H:%M:%S.%f")[:-3] + "Z"


def describe_writer(path: str, windows) -> str:
    """``mtime <utc time>; written during <tests>`` or ``...outside any test window (...)`` for ``path``."""
    try:
        mtime_ns = os.lstat(path).st_mtime_ns
    except OSError:
        return "mtime unavailable: path no longer exists"
    names = containing(windows, mtime_ns)
    if names:
        shown = ", ".join(names[:_MAX_NAMED]) + (f" +{len(names) - _MAX_NAMED} more" if len(names) > _MAX_NAMED else "")
        return f"mtime {_iso(mtime_ns)}; written during {shown}"
    hint = preceding(windows, mtime_ns)
    tail = f"; last window to end before it: {hint}" if hint else ""
    return f"mtime {_iso(mtime_ns)}; outside any test window (lingering thread, child process or session hook){tail}"
