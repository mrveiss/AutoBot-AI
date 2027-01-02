# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Record how much each test module grows a pytest worker's memory (#23051).

On the self-hosted host each xdist worker grows to about 2 GB over a shard, and that growth, not the test count,
decides how many workers fit. What was missing is the measurement: which test files grow a worker the most. Loaded
with ``-p repo_tests.worker_rss_growth`` and armed by ``PYTEST_RSS_DIR``; unset, it does nothing, so a local run is
unaffected. Each worker appends to ``<dir>/rss-<worker>.jsonl`` one line per module as the module closes, with the
worker's resident set before the module's first test and after its last, the delta and the worker's peak so far. A
killed worker keeps the lines of the modules it finished; the one it was in is not recorded.
``scripts/ci/rss_growth_report.py`` sums and ranks them. The loadscope scheduler hands out test classes and a
module's plain functions as separate scopes, so a worker can leave a module and come back: one line is the worker's
growth across one uninterrupted interval of a module, not necessarily the whole module.

Linux only (``/proc/self/status``). Where it cannot be read the records carry ``rss_kb: null`` and the report says
so: an unreadable meter is named, never reported as zero growth.
"""

from __future__ import annotations

import json
import os
import warnings
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional

DIR_ENV = "PYTEST_RSS_DIR"
_STATUS = Path("/proc/self/status")


def read_rss_kb() -> Optional[tuple[int, int]]:
    """``(current, peak)`` resident set of this process in KiB, or None where ``/proc`` cannot say."""
    try:
        text = _STATUS.read_text(encoding="utf-8")
    except OSError:
        return None
    fields = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in ("VmRSS", "VmHWM"):
            fields[key] = int(rest.split()[0])
    if len(fields) != 2:
        return None
    return fields["VmRSS"], fields["VmHWM"]


@dataclass
class ModuleGrowth:
    module: str
    worker: str
    start_kb: Optional[int]
    end_kb: Optional[int]
    peak_kb: Optional[int]
    tests: int

    @property
    def delta_kb(self) -> Optional[int]:
        return None if self.start_kb is None or self.end_kb is None else self.end_kb - self.start_kb


def module_of_nodeid(nodeid: str) -> str:
    """The test module of a node id: everything before the first ``::``."""
    return nodeid.split("::", 1)[0]


class GrowthTracker:
    """Closes a module's record when the next test belongs to another module, and at the end of the session."""

    def __init__(
        self,
        worker: str,
        meter: Callable[[], Optional[tuple[int, int]]] = read_rss_kb,
        directory: Optional[Path] = None,
    ) -> None:
        self.worker = worker
        self.meter = meter
        self.directory = directory
        self.records: list[ModuleGrowth] = []
        self._open: Optional[ModuleGrowth] = None
        self._write_failed = False

    def _reading(self) -> tuple[Optional[int], Optional[int]]:
        got = self.meter()
        return (None, None) if got is None else got

    def test_started(self, nodeid: str) -> None:
        module = module_of_nodeid(nodeid)
        if self._open is not None and self._open.module != module:
            self.finish()
        if self._open is None:
            current, peak = self._reading()
            self._open = ModuleGrowth(module, self.worker, current, None, peak, 0)
        self._open.tests += 1

    def finish(self) -> None:
        if self._open is None:
            return
        current, peak = self._reading()
        self._open.end_kb, self._open.peak_kb = current, peak
        self.records.append(self._open)
        if self.directory is not None:
            self._append(self._open)
        self._open = None

    def _append(self, record: ModuleGrowth) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with open(self.directory / f"rss-{self.worker}.jsonl", "a", encoding="utf-8") as handle:
                handle.write(json.dumps({**asdict(record), "delta_kb": record.delta_kb}) + "\n")
        except OSError as exc:  # the measurement is advisory: a full disk must not fail the shard
            if not self._write_failed:
                self._write_failed = True
                warnings.warn(f"worker memory growth is not being recorded: {exc}", RuntimeWarning, stacklevel=2)


_tracker: Optional[GrowthTracker] = None


def pytest_configure(config) -> None:
    global _tracker
    directory = os.environ.get(DIR_ENV)
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if not directory or (worker is None and getattr(config.option, "numprocesses", None)):
        _tracker = None  # unset, or the xdist controller, which runs no test itself
        return
    _tracker = GrowthTracker(worker or "main", directory=Path(directory))


def pytest_runtest_logstart(nodeid, location) -> None:
    if _tracker is not None:
        _tracker.test_started(nodeid)


def pytest_sessionfinish(session, exitstatus) -> None:
    if _tracker is not None:
        _tracker.finish()
