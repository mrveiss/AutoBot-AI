# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Scan-time bug prediction scoped to the scanned source's own repository (#22133).

One ``BugPredictor`` per source checkout, never one per process: the predictor for source A
is not reused for source B. The root is the scan root, accepted only when
``analytics_shared.git_root_of`` accepts it (a repository of its own, never an ancestor's), so a
checkout without its own ``.git`` yields no findings and a WARNING naming the reason.

Cache: an LRU of ``AUTOBOT_BUG_PREDICTOR_CACHE_SIZE`` roots (a scan fans out over many files of
one root, so per-file construction would re-read git history each time; a per-process singleton
is the bug). Lookups and construction hold one lock, since scans analyse files from threads.
A rejected root is cached too, so one scan logs its WARNING once rather than once per file.
Rejections are per scan: ``begin_scan`` evicts the root's entry (accepted or rejected) when a scan
starts, so a source fixed since (re-synced, cloned, ``git init``) is re-validated and a predictor
never reads git history older than its scan. The key is the resolved path, so two spellings of
one root share an entry.
"""

import threading
from collections import OrderedDict
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.status_enums import Severity

logger = get_logger(__name__)

BUG_PREDICTOR_CACHE_SIZE = env_int_clamped("AUTOBOT_BUG_PREDICTOR_CACHE_SIZE", 8, min_v=1)
HIGH_RISK_THRESHOLD = 70
CRITICAL_RISK_THRESHOLD = 85

# Programming and contract errors (a predictor whose result lacks a field the scan reads) are bugs, not
# per-file failures: they propagate so the scan fails loudly instead of reading as a clean [] (#22142).
CONTRACT_ERRORS = (AttributeError, TypeError, NameError)

_cache: "OrderedDict[str, Any]" = OrderedDict()


@dataclass
class ScanRun:
    """Bug-prediction failures of ONE scan run; two scans of one root never share it (#22142)."""

    failed_files: int = 0
    contract_errors: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _token: "Optional[Token]" = field(default=None, repr=False)

    def count_failed_file(self) -> None:
        with self._lock:
            self.failed_files += 1

    def count_contract_error(self) -> int:
        """Record one contract error; return the running count."""
        with self._lock:
            self.contract_errors += 1
            return self.contract_errors


# The scan run of the current task: per-file analysis runs in tasks and `to_thread` calls that inherit it.
# It is only inherited by `asyncio.to_thread` and tasks: `run_in_executor` and `submit` do not copy the context.
_scan_run: "ContextVar[Optional[ScanRun]]" = ContextVar("bug_prediction_scan_run", default=None)
# Contract errors that reach no scan run (a call outside a scan, or one that lost the context) land here, loudly.
_unscoped_run = ScanRun()
_cache_lock = threading.Lock()


def _build_predictor(scan_root: Path, factory: Callable[[str], Any]) -> Optional[Any]:
    """The predictor for `scan_root`, or None (with a WARNING) when the root is not accepted."""
    from api.analytics_shared import NOT_A_GIT_REPOSITORY, git_root_of

    try:
        repo = git_root_of(scan_root)
    except OSError as e:
        logger.warning("Bug prediction skipped for source root %s: %s", scan_root, e)
        return None
    if repo is None:
        logger.warning("Bug prediction skipped for source root %s: %s", scan_root, NOT_A_GIT_REPOSITORY)
        return None
    try:
        return factory(str(repo))
    except Exception as e:
        logger.warning(
            "Bug prediction skipped for source root %s: predictor failed (%s): %s", scan_root, type(e).__name__, e
        )
        return None


def _cache_key(scan_root: Path) -> str:
    """One key per root however it is spelled."""
    try:
        return str(Path(scan_root).resolve())
    except (OSError, RuntimeError):
        return str(scan_root)


def begin_scan(scan_root: Path) -> ScanRun:
    """Start a scan run: forget `scan_root`'s cached predictor or rejection so this scan re-validates it.

    Returns this run's own failure counts, which the calling task and everything it spawns report into.
    The caller ends it with `end_scan` (try/finally), so a stale run never outlives its scan.
    """
    with _cache_lock:
        _cache.pop(_cache_key(scan_root), None)
    run = ScanRun()
    run._token = _scan_run.set(run)
    return run


def end_scan(run: ScanRun) -> None:
    """Leave `run`'s scope: the current-run variable returns to what it was before `begin_scan`."""
    token, run._token = run._token, None
    if token is not None:
        _scan_run.reset(token)


def record_contract_error() -> int:
    """Count a contract error against the current scan run and return its running count.

    With no scan run in this context, the error is counted in a process-wide fallback and a WARNING names it each time,
    so bug prediction moved onto a context-dropping executor cannot read as clean.
    """
    run = _scan_run.get()
    if run is not None:
        return run.count_contract_error()
    logger.warning("Bug prediction contract error outside any scan run: counted in the process-wide fallback")
    return _unscoped_run.count_contract_error()


def predictor_for_root(scan_root: Path, factory: Callable[[str], Any]) -> Optional[Any]:
    """Cached per-root predictor; None when the root's checkout is rejected."""
    key = _cache_key(scan_root)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
        predictor = _build_predictor(scan_root, factory)
        _cache[key] = predictor
        while len(_cache) > BUG_PREDICTOR_CACHE_SIZE:
            _cache.popitem(last=False)
        return predictor


def _problem_from(risk_assessment: Any) -> Optional[Dict]:
    """The scan finding for a high-risk assessment, else None."""
    risk = risk_assessment.risk_score
    if risk < HIGH_RISK_THRESHOLD:
        return None
    tips = [risk_assessment.recommendation] if risk_assessment.recommendation else []
    tips += risk_assessment.prevention_tips
    return {
        "type": "bug_prediction_high_risk",
        "severity": (Severity.HIGH if risk >= CRITICAL_RISK_THRESHOLD else Severity.MEDIUM).value,
        "line": 1,
        "description": (f"High bug risk score: {risk:.0f}/100. Risk level: {risk_assessment.risk_level.value}"),
        "suggestion": "; ".join(tips[:3]) if tips else "Review code complexity",
    }


def run_bug_prediction(file_path: str, scan_root: Optional[Path], factory: Callable[[str], Any]) -> List[Dict]:
    """Bug-prediction findings for `file_path` from its own source's repository, else none."""
    if scan_root is None:
        logger.warning("Bug prediction skipped for %s: the scan carries no source root", file_path)
        return []
    predictor = predictor_for_root(scan_root, factory)
    if predictor is None:
        return []
    try:
        problem = _problem_from(predictor.analyze_file(file_path))
    except CONTRACT_ERRORS:
        raise  # a bug in the predictor or this module: the caller reports it once (`run_bug_prediction_reporting`)
    except Exception:
        run = _scan_run.get()
        if run is not None:
            run.count_failed_file()
        logger.exception("Bug prediction failed for %s under source root %s", file_path, scan_root)
        return []
    return [problem] if problem else []


def run_bug_prediction_reporting(
    file_path: str, scan_root: Optional[Path], factory: Callable[[str], Any]
) -> List[Dict]:
    """`run_bug_prediction`, keeping the file's other results when bug prediction itself is broken.

    A contract error is a bug in bug prediction, not in the file: it is counted in the scan stats and logged once.
    """
    try:
        return run_bug_prediction(file_path, scan_root, factory)
    except CONTRACT_ERRORS:
        if record_contract_error() == 1:
            logger.exception("Bug prediction is broken (contract error), first seen on %s", file_path)
        return []
