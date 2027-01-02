# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The cross-language task holds its source's claim while it runs and drops it when it ends (#22612)."""

from __future__ import annotations

import asyncio
import sys
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from tasks import cross_language_tasks as module
from utils import cross_language_runs as runs

_RAW_CAUSE = "boom /srv/private/tree"


@pytest.fixture
def claim(monkeypatch):
    """The run store, recorded; and a source that resolves."""
    store = MagicMock()
    for name in ("hold_analysis", "release_analysis", "publish_result", "note_run_outcome"):
        mock = AsyncMock(return_value=True)
        monkeypatch.setattr(runs, name, mock)
        setattr(store, name, mock)
    monkeypatch.setattr(runs, "renewing_claim", MagicMock())
    monkeypatch.setattr(module, "_scan_root_or_refusal", AsyncMock(return_value=(Path("/src"), None)))
    return store


def _run(monkeypatch, detector_outcome):
    monkeypatch.setattr(module, "_run_detector", detector_outcome)
    return module.run_cross_language_analysis_task.apply(args=["A"], task_id="t1")


def _analysis(errors):
    analysis = MagicMock(errors=errors)
    analysis.to_dict.return_value = {"analysis_id": "cla_1"}
    return analysis


def test_a_finished_run_publishes_and_releases(claim, monkeypatch):
    result = _run(monkeypatch, AsyncMock(return_value=_analysis([])))

    assert result.result["result"] == {"analysis_id": "cla_1"}
    claim.publish_result.assert_awaited_once_with("A", "t1")
    claim.note_run_outcome.assert_awaited_once_with("A", True, timed_out=False)
    claim.release_analysis.assert_awaited_once_with("A", "t1")


def test_the_result_is_published_only_after_it_is_stored(claim, monkeypatch):
    """The detector's own coroutine publishes nothing: ``after_return`` does, once Celery has the result."""
    monkeypatch.setattr(module, "_run_detector", AsyncMock(return_value=_analysis([])))

    asyncio.run(module._analyse("t1", "A", True, True, "now"))

    claim.publish_result.assert_not_awaited()


def test_errors_the_detector_swallowed_are_a_failure_without_their_text(claim, monkeypatch):
    result = _run(monkeypatch, AsyncMock(return_value=_analysis([_RAW_CAUSE])))

    assert result.result == {"status": "error", "message": runs.FAILED_MESSAGE}
    claim.publish_result.assert_not_awaited()
    claim.note_run_outcome.assert_awaited_once_with("A", False, timed_out=False)
    claim.release_analysis.assert_awaited_once_with("A", "t1")


def test_a_raising_run_releases(claim, monkeypatch):
    result = _run(monkeypatch, AsyncMock(side_effect=RuntimeError(_RAW_CAUSE)))

    assert result.failed()
    claim.publish_result.assert_not_awaited()
    claim.release_analysis.assert_awaited_once_with("A", "t1")


def test_a_run_another_took_over_does_not_scan(claim, monkeypatch):
    claim.hold_analysis.return_value = False
    detector = AsyncMock()

    assert _run(monkeypatch, detector).result["status"] == "error"
    detector.assert_not_awaited()


def test_a_run_over_its_time_limit_says_so_and_releases(claim, monkeypatch):
    result = _run(monkeypatch, AsyncMock(side_effect=TimeoutError()))

    assert result.result == {"status": "error", "message": runs.TIMED_OUT_MESSAGE}
    claim.note_run_outcome.assert_awaited_once_with("A", False, timed_out=True)
    claim.release_analysis.assert_awaited_once_with("A", "t1")


def test_the_task_outlasts_the_run_it_bounds():
    task = module.run_cross_language_analysis_task
    assert runs.RUN_TIMEOUT_SECONDS < task.soft_time_limit < task.time_limit


async def test_the_claim_is_renewed_while_the_loop_is_blocked(monkeypatch):
    """The renewal has its own thread: this block never yields to an event loop."""
    renewed = threading.Event()
    monkeypatch.setattr(runs, "LEASE_SECONDS", 0.04)
    monkeypatch.setattr(runs, "renew_sync", lambda *_a, **_k: renewed.set() or True)

    async with runs.renewing_claim("A", "t1"):
        assert renewed.wait(timeout=10)


@pytest.mark.parametrize("still_held", [True, False])
async def test_a_claim_that_expired_under_a_live_run_is_taken_again(monkeypatch, still_held):
    renewed, retaken = threading.Event(), threading.Event()
    monkeypatch.setattr(runs, "LEASE_SECONDS", 0.04)
    monkeypatch.setattr(runs, "renew_sync", lambda *_a, **_k: renewed.set() or still_held)
    monkeypatch.setattr(runs, "try_acquire_sync", lambda *_a, **kw: retaken.set() if kw["task_id"] == "t1" else None)

    async with runs.renewing_claim("A", "t1"):
        assert (renewed if still_held else retaken).wait(timeout=10)

    assert retaken.is_set() is not still_held  # leaving the block waited for the renewer's last turn


def test_a_replaced_task_leaves_the_newer_runs_outcome(claim, monkeypatch):
    claim.hold_analysis.return_value = False

    _run(monkeypatch, AsyncMock())

    claim.note_run_outcome.assert_not_awaited()
    claim.publish_result.assert_not_awaited()
    claim.release_analysis.assert_not_awaited()


def _real_detector(monkeypatch):
    """``_run_detector`` with the real detector, its file scan stubbed to find nothing."""
    from code_intelligence.cross_language_patterns import detector as detector_module

    package = sys.modules["code_intelligence.cross_language_patterns"]  # a stub under the root conftest
    real = detector_module.CrossLanguagePatternDetector
    monkeypatch.setattr(package, "CrossLanguagePatternDetector", real, raising=False)
    scan = MagicMock(python_patterns=[], typescript_patterns=[], vue_patterns=[])
    monkeypatch.setattr(real, "_scan_tree", AsyncMock(return_value=scan))
    return real


async def _hang(*_args, **_kwargs):
    await asyncio.Event().wait()


async def test_a_semantic_step_over_its_limit_keeps_the_other_findings(monkeypatch, tmp_path):
    real = _real_detector(monkeypatch)
    monkeypatch.setattr(real, "_find_semantic_matches", _hang)
    monkeypatch.setattr(runs, "SEMANTIC_TIMEOUT_SECONDS", 0.05)
    found = [MagicMock()]
    monkeypatch.setattr(real, "_find_dto_mismatches", AsyncMock(return_value=found))
    monkeypatch.setattr(real, "_convert_to_cross_language_patterns", MagicMock())

    analysis = await asyncio.wait_for(module._run_detector(tmp_path, "A", True, False), timeout=30)

    assert analysis.errors == [] and analysis.dto_mismatches == found and analysis.pattern_matches == []
    assert analysis.incomplete == ["Semantic comparison did not finish in its time limit"]


def test_the_semantic_step_gets_no_more_than_the_run_has_left(monkeypatch, tmp_path):
    """A long scan leaves the step less than its own limit, and the other findings are kept (#22612)."""
    real = _real_detector(monkeypatch)
    detector = real(project_root=str(tmp_path), scan_limit_s=1000, semantic_limit_s=500)
    assert detector._semantic_time_left() == 500, "no run is going"
    monkeypatch.setitem(real._semantic_time_left.__globals__, "time", MagicMock(time=lambda: 10_000.0))

    for scan_took, expected in [(100, 500), (700, 250), (990, 0)]:
        detector._run_ends = 10_000.0 - scan_took + 1000
        assert detector._semantic_time_left() == pytest.approx(expected)


async def test_a_run_over_its_limit_is_cut_off(monkeypatch, tmp_path):
    real = _real_detector(monkeypatch)
    monkeypatch.setattr(real, "_find_dto_mismatches", _hang)
    monkeypatch.setattr(runs, "RUN_TIMEOUT_SECONDS", 0.05)

    run = asyncio.ensure_future(module._run_detector(tmp_path, "A", False, False))
    done, _ = await asyncio.wait({run}, timeout=30)

    assert done, "the run's own limit did not cut it off"
    with pytest.raises((asyncio.TimeoutError, TimeoutError)):
        run.result()
