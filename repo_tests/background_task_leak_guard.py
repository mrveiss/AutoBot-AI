# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Repo-wide pytest plugin: a test must not leave a ``fire_and_forget`` task pending (#23031).

``autobot_shared.async_compat.fire_and_forget`` retains each task it spawns until it
completes. A test body that returns while one is still pending leaks it into whatever
runs next, and pytest-asyncio then closes the loop under it ("Task was destroyed but
it is pending").

This is a ``pytest_runtest_call`` hook wrapper, not a fixture: pytest-asyncio closes the
loop in fixture teardown and that drops the tasks from the retained set, so a fixture's
post-yield check sees nothing. The wrapper runs while the loop is still open.

Ratchet (shrink-only, see ``docs/developer/RATCHET_BASELINES.md``):

* a leaking test that is not in ``background_task_leak_baseline.txt`` FAILS, naming the tasks;
* a baseline entry whose test RAN and no longer leaks is STALE and fails the session, so the
  file can only shrink. A skipped or deselected test never ran, so its entry is not stale.

Under xdist the body runs in a worker and the verdict is reached on the controller: each
worker ships its leaks and the baselined tests it ran through ``workeroutput``.

The guard only reports. It never cancels or discards a leaked task.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from repo_tests._ratchet_base import added_entries, base_text

from autobot_shared.async_compat import pending_background_tasks
from tools.lint._comment_syntax import code_lines

_BASELINE_ENV = "AUTOBOT_BGTASK_LEAK_BASELINE"
_BASELINE_NAME = "background_task_leak_baseline.txt"
_SECTION_TITLE = "background-task leakers (#23031)"
_OUTPUT_LEAKS = "bgtask_leaks"
_OUTPUT_RAN = "bgtask_ran_baselined"
_OUTPUT_MASKED = "bgtask_masked"

_BASELINE: frozenset[str] = frozenset()
#: nodeid -> sorted task names, for tests that ran in THIS process (workers merge in on the controller).
_LEAKS: dict[str, list[str]] = {}
#: nodeids of baselined tests whose body returned normally in this process.
_RAN_BASELINED: set[str] = set()
#: unbaselined tests whose body returned normally AND leaked: the guard fails them with pytest.fail.
#: A raising body is excluded: it did fail. Only meaningful in the process that ran the body.
_CANDIDATES: set[str] = set()
#: the candidates whose call report became XFAIL: the guard's own pytest.fail was swallowed, so these
#: alone decide the verdict. Decided from the outcome, never the marker (``condition=False`` or a
#: non-matching ``raises=`` leaves the failure real).
_MASKED: set[str] = set()


def _baseline_path() -> Path:
    override = os.environ.get(_BASELINE_ENV)
    return Path(override) if override else Path(__file__).with_name(_BASELINE_NAME)


def _parse_baseline(source: str | Path) -> frozenset[str]:
    """One nodeid per line; blank lines and ``#`` comments are ignored."""
    lines = (entry.text.strip() for entry in code_lines(source, name=_BASELINE_NAME))
    return frozenset(line for line in lines if line)


def _load_baseline(path: Path) -> frozenset[str]:
    """The nodeids in *path*; an absent file allows nothing."""
    return _parse_baseline(path) if path.is_file() else frozenset()


def baseline_additions(root: Path, current: frozenset[str]) -> list[str]:
    """Nodeids in *current* that the base revision's baseline does not hold (#23031, shrink-only).

    Same base as every other ratchet (``_ratchet_base.base_commit``). A base without the file is the initial
    freeze, so nothing is an addition; removals are never reported.
    """
    text = base_text(root, f"repo_tests/{_BASELINE_NAME}")
    return [] if text is None else added_entries(current, _parse_baseline(text))


def pytest_configure(config: pytest.Config) -> None:
    global _BASELINE
    _BASELINE = _load_baseline(_baseline_path())
    _LEAKS.clear()
    _RAN_BASELINED.clear()
    _CANDIDATES.clear()
    _MASKED.clear()


def _leaked_names(before: frozenset) -> list[str]:
    """Names of tasks spawned during the body that are still pending."""
    return sorted(task.get_name() for task in pending_background_tasks() - before if not task.done())


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item):
    before = pending_background_tasks()
    try:
        result = yield
    except pytest.skip.Exception:
        raise  # a skipped body did not run to completion: no verdict, and its entry is not stale
    except BaseException:
        _record(item.nodeid, _leaked_names(before), completed=False)
        raise  # the test already failed; do not mask its own error with ours
    names = _leaked_names(before)
    _record(item.nodeid, names)
    if names and item.nodeid not in _BASELINE:
        _CANDIDATES.add(item.nodeid)
        pytest.fail(
            f"test left background task(s) pending: {', '.join(names)}. Await or cancel what the test "
            f"owns, or make the code path stop spawning it; the baseline only shrinks.",
            pytrace=False,
        )
    return result


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """A candidate whose call report is an xfail outcome had its leak failure masked.

    Decided in the process that ran the body (the xdist worker): only it holds the candidates, and a
    worker's masked set reaches the controller once, through ``workeroutput``. The controller also gets
    this hook for every relayed report, but its candidate set is empty, so it can never count twice.
    """
    if report.when == "call" and hasattr(report, "wasxfail") and report.nodeid in _CANDIDATES:
        _MASKED.add(report.nodeid)


def _record(nodeid: str, names: list[str], completed: bool = True) -> None:
    """Only a body that returned normally counts as ran-and-clean; a raising one may not have spawned yet."""
    if completed and nodeid in _BASELINE:
        _RAN_BASELINED.add(nodeid)
    if names:
        _LEAKS[nodeid] = names


def _stale() -> list[str]:
    """Baselined tests that ran and no longer leak."""
    return sorted(_RAN_BASELINED - _LEAKS.keys())


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    workeroutput = getattr(session.config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput[_OUTPUT_LEAKS] = dict(_LEAKS)
        workeroutput[_OUTPUT_RAN] = sorted(_RAN_BASELINED)
        workeroutput[_OUTPUT_MASKED] = sorted(_MASKED)
        return
    if (_stale() or _MASKED) and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: object, error: object) -> None:
    """Merge a worker's findings in. ``optionalhook``: xdist-less runs have no such hookspec."""
    output = getattr(node, "workeroutput", None) or {}
    _LEAKS.update({nodeid: list(names) for nodeid, names in output.get(_OUTPUT_LEAKS, {}).items()})
    _RAN_BASELINED.update(output.get(_OUTPUT_RAN, []))
    _MASKED.update(output.get(_OUTPUT_MASKED, []))


def pytest_terminal_summary(terminalreporter: object, exitstatus: int) -> None:
    """Print every leaker as ``nodeid<TAB>task names``: the CI log yields the baseline."""
    stale = _stale()
    if not _LEAKS and not stale:
        return
    terminalreporter.section(_SECTION_TITLE, sep="=", red=bool(stale or _MASKED), bold=True)
    for nodeid in sorted(_LEAKS):
        terminalreporter.write_line(f"{nodeid}\t{', '.join(_LEAKS[nodeid])}")
    for nodeid in stale:
        terminalreporter.write_line(
            f"STALE: {nodeid} ran and no longer leaks; remove it from {_BASELINE_NAME}", red=True
        )
    for nodeid in sorted(_MASKED):
        terminalreporter.write_line(f"LEAK (masked by xfail): {nodeid}", red=True)
