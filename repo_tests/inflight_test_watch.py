# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Name the test a hung shard is stuck in, and fail it below the step timeout (#23190).

Stack run 49340859977 shard 7/8 hung at 99%: ``-q`` prints no node id, the faulthandler
dump showed only execnet / pytest_asyncio / ``selectors.select`` frames (a suspended test
coroutine is not on the thread stack), and the step timeout killed pytest before the crash
gate could say anything. Two things here, both opt-in by environment so a local run is
unaffected:

* ``PYTEST_INFLIGHT_DIR`` -- the node id of the running test is written to
  ``<dir>/<PYTEST_XDIST_WORKER or main>`` at ``logstart`` and the file is emptied at
  ``logfinish``, so a file that is still non-empty after the step died names its test.
* ``PYTEST_TEST_TIMEOUT_S`` -- a SIGALRM armed over a test's setup/call/teardown. When it
  fires it prints the node id, every thread's stack and every asyncio task's stack, then
  raises ``pytest.fail`` so the test fails by name and the shard still reports. The worker
  is not killed: ``--max-worker-restart=0`` would end the whole shard on a dead worker.

Not armed off the main thread or where SIGALRM does not exist (Windows).
"""

from __future__ import annotations

import asyncio
import faulthandler
import math
import os
import signal
import sys
import threading
from pathlib import Path

import pytest

DIR_ENV = "PYTEST_INFLIGHT_DIR"
TIMEOUT_ENV = "PYTEST_TEST_TIMEOUT_S"
_MAX_TASKS = 200


#: One day. `signal.setitimer` raises OverflowError on a huge value (1e100), which would fail every item's setup;
#: a day is far above any CI step timeout, so a larger setting is a mistake and falls back like a malformed one.
MAX_SECONDS = 86400.0


def _env_seconds(name: str, default: float) -> float:
    """A malformed, non-finite or over-bound value falls back to the default: it must never abort the shard."""
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        return default
    return max(0.0, value) if math.isfinite(value) and value <= MAX_SECONDS else default


#: seconds the follow-up timer waits after the failure is raised, for a teardown that hangs as well
FOLLOWUP_S = _env_seconds("PYTEST_TEST_TIMEOUT_FOLLOWUP_S", 60.0)
_state: dict = {"file": None, "node": "", "limit": 0.0, "previous": None, "old_timer": (0.0, 0.0)}


def _inflight_file(config) -> Path | None:
    directory = os.environ.get(DIR_ENV)
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if not directory or (worker is None and getattr(config.option, "numprocesses", None)):
        return None  # unset, or the xdist controller, which only relays workers' logstart
    return Path(directory) / (worker or "main")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()


def pytest_configure(config) -> None:
    _state["file"] = _inflight_file(config)


def pytest_runtest_logstart(nodeid, location) -> None:
    if _state["file"] is not None:
        _write(_state["file"], nodeid)


def pytest_runtest_logfinish(nodeid, location) -> None:
    if _state["file"] is not None:
        _write(_state["file"], "")


def _limit() -> float:
    if not hasattr(signal, "SIGALRM") or threading.current_thread() is not threading.main_thread():
        return 0.0
    return _env_seconds(TIMEOUT_ENV, 0.0)


def _dump_tasks(out) -> None:
    try:
        tasks = asyncio.all_tasks(asyncio.get_running_loop())
    except RuntimeError:
        return  # no loop running in this thread
    out.write(f"asyncio tasks ({len(tasks)}):\n")
    for task in list(tasks)[:_MAX_TASKS]:
        task.print_stack(file=out)


def _emit(out, node: str, limit: float) -> None:
    out.write(f"\n::error::{node} still running after {limit:g}s ({TIMEOUT_ENV}); failing it, #23190\n")
    out.flush()
    faulthandler.dump_traceback(file=out, all_threads=True)
    _dump_tasks(out)
    out.flush()


def _on_alarm(signum, frame) -> None:
    node, limit = _state["node"], _state["limit"]
    _emit(sys.__stderr__, node, limit)
    path = _state["file"]
    if path is not None:
        # fd 2 is captured while a test runs, so stderr shows this only when the shard ends; this file is read at once
        with open(path.with_name(path.name + ".timeout"), "a", encoding="utf-8") as handle:
            _emit(handle, node, limit)
    # a one-shot follow-up so a hang in teardown after this failure is interrupted too; _disarm zeroes it
    signal.setitimer(signal.ITIMER_REAL, FOLLOWUP_S)
    pytest.fail(f"{node} still running after {limit:g}s ({TIMEOUT_ENV})", pytrace=False)


def _arm(nodeid: str) -> None:
    limit = _limit()
    if limit <= 0:
        return
    _state.update(node=nodeid, limit=limit, previous=signal.signal(signal.SIGALRM, _on_alarm))
    _state["old_timer"] = signal.setitimer(signal.ITIMER_REAL, limit)


def _disarm() -> None:
    if _state["previous"] is None:
        return
    try:
        signal.setitimer(signal.ITIMER_REAL, 0)  # first, so no alarm lands while the handler is swapped back
    finally:
        previous, old_timer = _state["previous"], _state["old_timer"]
        _state.update(previous=None, old_timer=(0.0, 0.0))  # cleared before restoring: never record _on_alarm
        signal.signal(signal.SIGALRM, previous)
        if old_timer[0] > 0:
            signal.setitimer(signal.ITIMER_REAL, *old_timer)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_setup(item):
    _arm(item.nodeid)
    yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item, nextitem):
    try:
        yield
    finally:
        _disarm()
