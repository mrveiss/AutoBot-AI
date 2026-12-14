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
_failed_files: Dict[str, int] = {}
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


def begin_scan(scan_root: Path) -> None:
    """Forget `scan_root`'s cached predictor or rejection so this scan re-validates it."""
    with _cache_lock:
        _cache.pop(_cache_key(scan_root), None)
        _failed_files.pop(_cache_key(scan_root), None)


def failed_file_count(scan_root: Path) -> int:
    """Files of this scan whose bug prediction failed (I/O, parse, git), so an empty result is not read as clean."""
    with _cache_lock:
        return _failed_files.get(_cache_key(scan_root), 0)


def _count_failure(scan_root: Path) -> None:
    with _cache_lock:
        key = _cache_key(scan_root)
        _failed_files[key] = _failed_files.get(key, 0) + 1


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
        logger.exception("Bug prediction contract error for %s under source root %s", file_path, scan_root)
        raise
    except Exception:
        _count_failure(scan_root)
        logger.exception("Bug prediction failed for %s under source root %s", file_path, scan_root)
        return []
    return [problem] if problem else []
