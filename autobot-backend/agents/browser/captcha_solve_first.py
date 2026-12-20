# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Solve-first CAPTCHA handling for the research browser (#23522).

The owner's rule: the agent tries to solve a CAPTCHA first, and only an unsolved one
becomes a user request. ``solve_or_escalate`` runs the one agent-side pipeline
(``CaptchaSolverPipeline`` with its human stage switched off) synchronously, fills and
verifies the answer, and on failure starts ``CaptchaHumanLoop`` as a background task so
the HTTP request path returns at once and ``GET /api/captcha/pending`` shows the entry.
"""

from __future__ import annotations

import asyncio
import functools
import weakref
from typing import Any

from agents.browser.captcha_page_actions import fill_text_answer
from agents.browser.captcha_solver import CaptchaDetector, CaptchaSolverPipeline
from autobot_shared.captcha_types import CaptchaSolveResult, CaptchaType
from autobot_shared.env_utils import env_float, env_int
from autobot_shared.logging_manager import get_logger
from research_browser_interaction import JS_CAPTCHA_PRESENT, JS_CLEAR_INTERACTION_FLAG
from services.captcha_human_loop import get_captcha_human_loop

logger = get_logger(__name__)

AGENT_SOLVE_TIMEOUT_SECONDS = env_float("AUTOBOT_CAPTCHA_AGENT_SOLVE_TIMEOUT_SECONDS", 20.0)
VERIFY_ATTEMPTS = env_int("AUTOBOT_CAPTCHA_VERIFY_ATTEMPTS", 3)
VERIFY_DELAY_SECONDS = env_float("AUTOBOT_CAPTCHA_VERIFY_DELAY_SECONDS", 1.0)

_ANSWER_INPUT_SELECTORS = (
    'input[name*="captcha" i]',
    'input[id*="captcha" i]',
    'input[class*="captcha" i]',
)

# One live escalation per browser session; the task holds the page, the session is held weakly.
_escalations: dict[str, asyncio.Task] = {}
_cleanup_tasks: set[asyncio.Task] = set()


class AgentSolveStep(CaptchaSolverPipeline):
    """The one solver pipeline with its human stage off: the caller escalates on failure."""

    async def _human_fallback(self, page: Any, captcha_type: CaptchaType) -> CaptchaSolveResult:
        return CaptchaSolveResult(
            success=False,
            captcha_type=captcha_type,
            requires_human=True,
            method_used="agent_only",
            confidence_score=0.0,
            error_message="agent-side solve failed",
        )


async def _clear_flag(page: Any) -> None:
    """Clear the page's interaction flag; a failure (closed page, navigation) is logged, not raised."""
    try:
        await page.evaluate(JS_CLEAR_INTERACTION_FLAG)
    except Exception as exc:
        logger.warning("Could not clear the page interaction flag: %s", exc, exc_info=True)


async def _captcha_cleared(page: Any, url_before: str) -> bool:
    """Bounded re-check: cleared means no widget on the page, or the page moved on since the submit."""
    for _ in range(max(VERIFY_ATTEMPTS, 1)):
        await asyncio.sleep(VERIFY_DELAY_SECONDS)
        try:
            if page.url != url_before or not await page.evaluate(JS_CAPTCHA_PRESENT):
                await _clear_flag(page)
                return True
        except Exception as exc:  # page may be mid-navigation after the answer was submitted
            logger.warning("CAPTCHA re-check failed, retrying: %s", exc)
    return False


async def _agent_solve(page: Any, captcha_type: CaptchaType) -> bool:
    """Run the pipeline, fill its answer into the page and verify the CAPTCHA is gone."""
    try:
        step = AgentSolveStep()
        result = await asyncio.wait_for(step.solve(page, captcha_type), timeout=AGENT_SOLVE_TIMEOUT_SECONDS)
        if not (result.success and result.solution):
            return False
        url_before = page.url
        if not await fill_text_answer(page, result.solution, _ANSWER_INPUT_SELECTORS):
            return False
        return await _captcha_cleared(page, url_before)
    except Exception as exc:
        logger.warning("Agent-side CAPTCHA solve failed: %s", exc, exc_info=True)
        return False


def _reset_session(session: Any, expected_message: str | None) -> None:
    """Clear the interaction state, but only if no newer interaction replaced the one escalated."""
    if session.interaction_message != expected_message:
        return
    session.interaction_required = False
    session.interaction_message = ""
    session.status = "active"


def _schedule_flag_clear(page: Any) -> None:
    """Clear the page flag from a done-callback; the task is held so it is not collected mid-run."""
    task = asyncio.get_running_loop().create_task(_clear_flag(page))
    _cleanup_tasks.add(task)
    task.add_done_callback(_cleanup_tasks.discard)


def _escalation_outcome(session_id: str, task: asyncio.Task) -> bool:
    """Log how the escalation ended; True when the user solved it."""
    if task.cancelled():
        logger.warning("CAPTCHA escalation cancelled for session %s", session_id)
    elif task.exception() is not None:
        logger.error("CAPTCHA escalation failed for session %s", session_id, exc_info=task.exception())
    else:
        return bool(getattr(task.result(), "success", False))  # None: the session was gone before the wait began
    return False


def _on_escalation_done(session_id: str, session_ref: weakref.ref, page: Any, state: dict, task: asyncio.Task) -> None:
    """Reset the session however the escalation ended; on a user solve also clear the page flag."""
    _escalations.pop(session_id, None)
    solved = _escalation_outcome(session_id, task)
    session = session_ref()
    if session is not None:
        _reset_session(session, state.get("message"))
    if solved:
        _schedule_flag_clear(page)


async def _run_escalation(
    service: Any, session_ref: weakref.ref, state: dict, url: str, captcha_type: CaptchaType
) -> Any:
    """Record the interaction message the caller set, then wait on the human loop."""
    session = session_ref()
    if session is None:
        return None
    state["message"] = session.interaction_message
    return await service.request_human_intervention(page=session.page, url=url, captcha_type=captcha_type.value)


def _escalate(session: Any, url: str, captcha_type: CaptchaType) -> None:
    """Start CaptchaHumanLoop in the background; at most one live entry per session.

    The loop keeps its own OCR auto-solve until #23525 folds it into the pipeline.
    """
    existing = _escalations.get(session.session_id)
    if existing is not None and not existing.done():
        return
    ref, state = weakref.ref(session), {}
    coro = _run_escalation(get_captcha_human_loop(), ref, state, url, captcha_type)
    task = asyncio.create_task(coro, name=f"captcha-human-{session.session_id}")
    _escalations[session.session_id] = task
    task.add_done_callback(functools.partial(_on_escalation_done, session.session_id, ref, session.page, state))


def cancel_escalation(session_id: str) -> None:
    """Cancel the session's live CAPTCHA escalation (session close) so no pending entry outlives the page."""
    task = _escalations.get(session_id)
    if task is not None and not task.done():
        task.cancel()


async def _detect_type(page: Any) -> CaptchaType | None:
    """Classify the CAPTCHA; None when the page cannot be read."""
    try:
        return CaptchaDetector().detect(await page.content())
    except Exception as exc:
        logger.warning("CAPTCHA detection failed: %s", exc, exc_info=True)
        return None


async def solve_or_escalate(session: Any, url: str) -> bool:
    """Try an agent-side solve; on failure register a pending CAPTCHA in the background.

    A detected CAPTCHA always ends solved or escalated, never in a fallback that ignores it.

    Args:
        session: A research browser session (``page``, ``session_id`` and the interaction fields).
        url: The URL the CAPTCHA was met on.

    Returns:
        True when the agent solved it (no user request), False when it was escalated.
    """
    captcha_type = await _detect_type(session.page)
    if captcha_type is not None and await _agent_solve(session.page, captcha_type):
        logger.info("CAPTCHA solved agent-side for session %s", session.session_id)
        return True
    _escalate(session, url, captcha_type or CaptchaType.UNKNOWN)
    return False
