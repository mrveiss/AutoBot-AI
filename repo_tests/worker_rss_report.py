# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Repo-wide pytest plugin: every run names the test modules that grew the worker's memory (#23021).

CI xdist workers were OOM-killed at 3.2-3.5 GB resident and nothing said which module did it. This
plugin samples ``ru_maxrss`` (peak) and ``/proc/self/statm`` (current RSS, so a released spike still
shows as a peak delta) once per MODULE boundary, never per test, and keeps the top
``AUTOBOT_WORKER_RSS_TOP_N`` modules by growth per worker.

Under xdist each worker ships its list through ``workeroutput``; the controller prints one section.
A worker that dies never reaches ``workeroutput``, so each worker also appends a JSON line to a file
under ``$RUNNER_TEMP`` (else the system tmp dir) at every boundary, naming the module now running.
The controller prints the crashed worker's last lines from that file.

Measurement only: it never fails, skips or reorders a test, and every error is logged, not raised.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from pathlib import Path

import pytest

from autobot_shared.env_utils import env_int_clamped

try:
    import resource
except ImportError:  # Windows: no getrusage, so no report
    resource = None

# stdlib logging on purpose: ``autobot_shared.logging_manager`` imports ``config`` from autobot-backend, which
# binds backend ``services``/``models`` before autobot-slm-backend/conftest.py installs its own roots.
# This plugin imports nothing lazily inside its hooks, so the import-time guard
# (root_plugins_bind_no_backend_package_test) covers every import it can make.
logger = logging.getLogger(__name__)

#: how many modules each worker keeps; env-backed, never hardcoded at the call site.
WORKER_RSS_TOP_N = env_int_clamped("AUTOBOT_WORKER_RSS_TOP_N", 15, 1, 200)
#: how many trailing lines of a crashed worker's file the controller prints.
WORKER_RSS_CRASH_TAIL = env_int_clamped("AUTOBOT_WORKER_RSS_CRASH_TAIL", 3, 0, 50)
_SECTION_TITLE = "worker memory: top modules by RSS growth"
_OUTPUT_KEY = "worker_rss_report"
_TOKEN_KEY = "worker_rss_token"
_MB = 1024 * 1024

#: module -> (growth_mb, peak_mb_at_close) for modules closed in THIS process.
_MODULE_GROWTH: dict[str, tuple[float, float]] = {}
#: (worker, module, growth_mb, final_peak_mb) merged from every worker on the controller.
_MERGED_ROWS: list[tuple[str, str, float, float]] = []
#: worker id -> last lines of its crash file, for workers that never reported.
_CRASHED: dict[str, list[str]] = {}
_SAMPLER: dict = {"module": None, "start": (0.0, 0.0), "path": None, "worker": "master", "controller": False}


def _peak_mb() -> float:
    """Peak RSS in MB: ``ru_maxrss`` is KB on Linux, bytes on macOS."""
    if resource is None:
        return 0.0
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return raw / _MB if sys.platform == "darwin" else raw / 1024


def _current_mb() -> float:
    """Current RSS in MB from ``/proc/self/statm`` (Linux); 0.0 elsewhere."""
    try:
        with open("/proc/self/statm", encoding="utf-8") as handle:
            return int(handle.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / _MB
    except (OSError, ValueError, IndexError):
        return 0.0


def _top() -> list[tuple[str, float, float]]:
    ranked = sorted(_MODULE_GROWTH.items(), key=lambda item: item[1][0], reverse=True)
    return [(mod, grow, peak) for mod, (grow, peak) in ranked[:WORKER_RSS_TOP_N]]


def _crash_dir() -> Path:
    return Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())


def _crash_file(token: str, worker: str) -> Path:
    return _crash_dir() / f"autobot-worker-rss-{token}-{worker}.jsonl"


def _append_line(running: str | None, peak: float, current: float) -> None:
    """One JSON line per boundary: the module now running plus the running top-N."""
    path = _SAMPLER["path"]
    if path is None:
        return
    line = {
        "worker": _SAMPLER["worker"],
        "running": running,
        "peak_mb": round(peak, 1),
        "rss_mb": round(current, 1),
        "top": [[mod, round(grow, 1)] for mod, grow, _ in _top()],
    }
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")


def _boundary(next_module: str | None) -> None:
    """Close the running module and open *next_module* from ONE getrusage + statm sample."""
    peak, current = _peak_mb(), _current_mb()
    running = _SAMPLER["module"]
    if running is not None:
        start_peak, start_current = _SAMPLER["start"]
        growth = max(peak - start_peak, current - start_current)
        # a module split across several runs on one worker (xdist load) sums its visits
        _MODULE_GROWTH[running] = (_MODULE_GROWTH.get(running, (0.0, 0.0))[0] + growth, peak)
    _SAMPLER["module"], _SAMPLER["start"] = next_module, (peak, current)
    try:
        _append_line(next_module, peak, current)
    except OSError:
        # the crash file is best effort: its failure must not cost the worker its published rows
        logger.exception("worker RSS crash-file write failed")


def _is_xdist_controller(config: pytest.Config, workerinput: dict) -> bool:
    """True on the xdist controller: no ``workerinput``, ``dist`` not "no" and a non-empty ``tx``.

    xdist's ``pytest_cmdline_main`` (tryfirst) turns ``-n N`` into ``dist=load`` plus ``tx=["popen"]*N``
    and ``-n 0`` into ``dist=no`` plus ``tx=[]``, all before configure runs. A bare ``--dist=load``
    leaves ``tx`` empty, so tests run in-process and this process is not a controller.
    """
    if workerinput:
        return False
    return config.getoption("dist", "no") != "no" and bool(config.getoption("tx", None))


def pytest_configure(config: pytest.Config) -> None:
    _MODULE_GROWTH.clear()
    _MERGED_ROWS.clear()
    _CRASHED.clear()
    workerinput = getattr(config, "workerinput", None) or {}
    _SAMPLER.update(module=None, start=(0.0, 0.0), path=None, worker=workerinput.get("workerid", "master"))
    _SAMPLER["controller"] = _is_xdist_controller(config, workerinput)
    token = workerinput.get(_TOKEN_KEY)
    if token:
        _SAMPLER["path"] = _crash_file(token, _SAMPLER["worker"])


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node) -> None:
    """Controller side: hand every worker the token that names its crash file."""
    node.workerinput[_TOKEN_KEY] = str(os.getpid())


def pytest_runtest_logstart(nodeid: str, location: object) -> None:
    if _SAMPLER["controller"]:  # the controller runs no tests; its RSS is not a worker's
        return
    module = nodeid.split("::", 1)[0]
    if module == _SAMPLER["module"]:
        return
    try:
        _boundary(module)
    except Exception:  # noqa: BLE001 - a measurement must never fail a run
        logger.exception("worker RSS boundary sample failed for %s", module)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    try:
        _boundary(None)
        workeroutput = getattr(session.config, "workeroutput", None)
        if workeroutput is not None:
            workeroutput[_OUTPUT_KEY] = {"worker": _SAMPLER["worker"], "peak_mb": _peak_mb(), "top": _top()}
    except Exception:  # noqa: BLE001
        logger.exception("worker RSS session-finish sample failed")


def _crash_tail_lines(path: Path) -> list[str]:
    if WORKER_RSS_CRASH_TAIL <= 0:
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return lines[-WORKER_RSS_CRASH_TAIL:]


def _collect_crash(node) -> None:
    worker = node.workerinput["workerid"]
    path = _crash_file(node.workerinput[_TOKEN_KEY], worker)
    if path.is_file():
        _CRASHED[worker] = _crash_tail_lines(path)
        path.unlink()


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error) -> None:
    """Merge a worker's report; a worker with none crashed, so read its file instead."""
    try:
        report = (getattr(node, "workeroutput", None) or {}).get(_OUTPUT_KEY)
        if not report:
            _collect_crash(node)
            return
        for mod, grow, _peak in report["top"]:
            _MERGED_ROWS.append((report["worker"], mod, grow, report["peak_mb"]))
        path = _crash_file(node.workerinput[_TOKEN_KEY], report["worker"])
        path.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        logger.exception("worker RSS merge failed")


def _report_rows() -> list[tuple[str, str, float, float]]:
    if _MERGED_ROWS:
        return sorted(_MERGED_ROWS, key=lambda row: row[2], reverse=True)
    if _SAMPLER["controller"]:  # every worker died: never present controller numbers as a worker row
        return []
    return [(_SAMPLER["worker"], mod, grow, peak) for mod, grow, peak in _top()]


def pytest_terminal_summary(terminalreporter, exitstatus: int) -> None:
    try:
        rows = _report_rows()
        if not rows and not _CRASHED:
            return
        terminalreporter.section(_SECTION_TITLE, sep="=", bold=True)
        for worker, mod, grow, peak in rows:
            terminalreporter.write_line(f"{worker}\t{mod}\t+{grow:.0f} MB\tworker peak {peak:.0f} MB")
        for worker, lines in sorted(_CRASHED.items()):
            terminalreporter.write_line(f"{worker}: CRASHED, last report lines:", red=True)
            for line in lines:
                terminalreporter.write_line(f"  {line}")
    except Exception:  # noqa: BLE001
        logger.exception("worker RSS summary failed")
