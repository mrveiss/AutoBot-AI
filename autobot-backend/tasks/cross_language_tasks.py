# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The cross-language analysis as a Celery task (#22612).

It used to run inside the POST request and end in a 504. Running it in a Celery worker also keeps its
file walk and comparisons off the API's event loop.
"""

import asyncio
from datetime import datetime, timezone

from celery import Task
from celery.exceptions import SoftTimeLimitExceeded

from autobot_shared.logging_manager import get_logger
from autobot_shared.worker_loop import run_in_worker_loop
from celery_app import celery_app
from tasks.analytics_tasks import _drain_after, _scan_root_or_refusal, _wrap
from utils import cross_language_runs as runs

logger = get_logger(__name__)

# Celery's own limits sit behind the run's: they replace a worker's defaults (the infra start script caps
# every task at ten minutes) and end a run whose blocked loop cannot act on its own timeout.
_SOFT_LIMIT_SECONDS = runs.RUN_TIMEOUT_SECONDS + 300
_HARD_LIMIT_SECONDS = _SOFT_LIMIT_SECONDS + 60


async def _finish_run(source_id: str, task_id: str, succeeded: bool, timed_out: bool) -> None:
    """Publish a successful run's stored result, then give the source's claim back."""
    try:
        published = succeeded and await runs.publish_result(source_id, task_id)
        await runs.note_run_outcome(source_id, published, timed_out=timed_out)
    finally:
        await runs.release_analysis(source_id, task_id)


class _ReleasesRunClaim(Task):
    """Publishes and releases once the task has ended, however it ended.

    ``after_return`` runs after the result is stored: the shared pointer never names a task that has no
    result yet, and ``runs.analysis_status`` relies on the same order.
    """

    def after_return(self, status, retval, task_id, args, kwargs, einfo):
        refused = isinstance(retval, dict) and retval.get("status") == "error"
        if refused and retval.get("replaced"):
            return  # the source's claim and last outcome belong to the run that took over
        timed_out = refused and retval.get("message") == runs.TIMED_OUT_MESSAGE
        run_in_worker_loop(_finish_run(args[0], task_id, status == "SUCCESS" and not refused, timed_out))


async def _run_detector(root, source_id: str, use_llm: bool, use_cache: bool):
    """One full detector run over *root*, bounded so a hung model call cannot keep it "running"."""
    from code_intelligence.cross_language_patterns import CrossLanguagePatternDetector

    detector = CrossLanguagePatternDetector(
        project_root=str(root),
        use_llm=use_llm,
        use_cache=use_cache,
        source_id=source_id,
        scan_limit_s=runs.RUN_TIMEOUT_SECONDS,
        semantic_limit_s=runs.SEMANTIC_TIMEOUT_SECONDS,
    )
    return await asyncio.wait_for(detector.run_analysis(), timeout=runs.RUN_TIMEOUT_SECONDS)


async def _analyse(task_id: str, source_id: str, use_llm: bool, use_cache: bool, started: str) -> dict:
    """Run the analysis under the source's claim; a refusal or failure is a ``status: error`` dict."""
    if not await runs.hold_analysis(source_id, task_id):
        return {"status": "error", "message": "Another analysis of this source took over", "replaced": True}
    root, refusal = await _scan_root_or_refusal(source_id)
    if refusal is not None:
        return refusal
    async with runs.renewing_claim(source_id, task_id):
        analysis = await _run_detector(root, source_id, use_llm, use_cache)
    if analysis.errors:  # run_analysis catches its own failures and lists them here
        logger.error("Cross-language analysis of %s failed: %d error(s)", source_id, len(analysis.errors))
        return {"status": "error", "message": runs.FAILED_MESSAGE}
    return _wrap(analysis.to_dict(), started)


@celery_app.task(
    bind=True,
    base=_ReleasesRunClaim,
    name="analytics.run_cross_language_analysis",
    soft_time_limit=_SOFT_LIMIT_SECONDS,
    time_limit=_HARD_LIMIT_SECONDS,
)
def run_cross_language_analysis_task(self, source_id: str, use_llm: bool = True, use_cache: bool = True) -> dict:
    """Celery entry point for one cross-language analysis of *source_id*."""
    started = datetime.now(tz=timezone.utc).isoformat()
    work = _analyse(self.request.id, source_id, use_llm, use_cache, started)
    try:
        # Not analytics_tasks._run_async: its wait is the worker loop's default, which may be shorter than ours.
        return run_in_worker_loop(_drain_after(work), timeout=_SOFT_LIMIT_SECONDS)
    except (asyncio.TimeoutError, TimeoutError, SoftTimeLimitExceeded):
        logger.error("Cross-language analysis of %s timed out", source_id)
        return {"status": "error", "message": runs.TIMED_OUT_MESSAGE}
