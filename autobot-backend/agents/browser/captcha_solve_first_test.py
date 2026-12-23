# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the solve-first CAPTCHA step (#23522)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.browser import captcha_solve_first as sf
from agents.browser.captcha_solver import CaptchaSolverPipeline
from research_browser_interaction import JS_CAPTCHA_PRESENT, JS_CLEAR_INTERACTION_FLAG
from research_browser_manager import ResearchBrowserSession
from services.captcha_human_loop import CaptchaResolutionStatus
from testkit.captcha_page_fakes import (
    MATH_HTML,
    PAGE_URL,
    TEXT_HTML,
    cancel_escalations,
    evaluated_scripts,
    install_production_loop,
    make_page,
    wait_until,
)

SID = "s-test"


def _session(page: MagicMock, message: str = "m") -> ResearchBrowserSession:
    """The real session type: ``_escalate`` holds it by weak reference, which a namespace stand-in cannot take."""
    session = ResearchBrowserSession(SID, "conv-test")
    session.page, session.interaction_required, session.interaction_message = page, True, message
    session.status = "waiting_for_user"
    return session


@pytest.fixture
def production_human_loop(monkeypatch):
    yield install_production_loop(monkeypatch)
    cancel_escalations()


@pytest.fixture(autouse=True)
def _fast_verify(monkeypatch):
    monkeypatch.setattr(sf, "VERIFY_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(sf, "VERIFY_ATTEMPTS", 2)


async def _escalated(loop, session) -> str:
    """Escalate *session* and wait until its single pending entry exists; return the captcha id."""
    assert await sf.solve_or_escalate(session, PAGE_URL) is False
    await wait_until(lambda: len(loop.get_pending_captchas()) == 1)
    return next(iter(loop.get_pending_captchas()))


async def _finish(loop, captcha_id: str, status=CaptchaResolutionStatus.SOLVED) -> None:
    task = sf._escalations[SID]
    await loop.mark_captcha_resolved(captcha_id, status)
    await task
    await wait_until(lambda: SID not in sf._escalations)


def test_agent_solve_step_is_the_one_pipeline():
    assert issubclass(sf.AgentSolveStep, CaptchaSolverPipeline)


@pytest.mark.asyncio
async def test_solved_math_fills_answer_verifies_and_clears_flag(production_human_loop):
    loop, ocr = production_human_loop
    page = make_page(MATH_HTML)
    assert await sf.solve_or_escalate(_session(page), PAGE_URL) is True
    assert page.fill.await_args.args[1] == "7"
    scripts = evaluated_scripts(page)
    assert JS_CAPTCHA_PRESENT in scripts
    assert JS_CLEAR_INTERACTION_FLAG in scripts
    assert loop.get_pending_captchas() == {}
    ocr.assert_not_awaited()
    assert sf._escalations == {}


@pytest.mark.asyncio
async def test_unsolved_captcha_creates_exactly_one_pending_entry_with_default_ocr(production_human_loop):
    loop, ocr = production_human_loop
    session = _session(make_page(TEXT_HTML))
    captcha_id = await _escalated(loop, session)
    assert await sf.solve_or_escalate(session, PAGE_URL) is False  # repeat navigation: still one entry
    assert len(loop.get_pending_captchas()) == 1
    ocr.assert_awaited_once()
    await _finish(loop, captcha_id)


@pytest.mark.asyncio
async def test_escalation_does_not_block_the_caller(production_human_loop):
    loop, _ = production_human_loop
    session = _session(make_page(TEXT_HTML))
    result = await asyncio.wait_for(sf.solve_or_escalate(session, PAGE_URL), timeout=2.0)
    assert result is False
    assert not sf._escalations[SID].done()
    await wait_until(lambda: len(loop.get_pending_captchas()) == 1)
    await _finish(loop, next(iter(loop.get_pending_captchas())))


@pytest.mark.asyncio
async def test_skip_resets_session_interaction_state(production_human_loop):
    loop, _ = production_human_loop
    session = _session(make_page(TEXT_HTML))
    captcha_id = await _escalated(loop, session)
    await _finish(loop, captcha_id, CaptchaResolutionStatus.SKIPPED)
    assert session.interaction_required is False
    assert session.status == "active"


@pytest.mark.asyncio
async def test_user_solve_resets_session_and_clears_page_flag(production_human_loop):
    loop, _ = production_human_loop
    page = make_page(TEXT_HTML)
    session = _session(page)
    captcha_id = await _escalated(loop, session)
    await _finish(loop, captcha_id, CaptchaResolutionStatus.SOLVED)
    await wait_until(lambda: JS_CLEAR_INTERACTION_FLAG in evaluated_scripts(page))
    assert session.interaction_required is False
    assert session.status == "active"


@pytest.mark.asyncio
async def test_newer_interaction_message_is_not_reset_by_a_late_skip(production_human_loop):
    loop, _ = production_human_loop
    session = _session(make_page(TEXT_HTML))
    captcha_id = await _escalated(loop, session)
    session.interaction_message = "a newer interaction"
    await _finish(loop, captcha_id, CaptchaResolutionStatus.SKIPPED)
    assert session.interaction_required is True
    assert session.interaction_message == "a newer interaction"


@pytest.mark.asyncio
async def test_failed_verify_escalates_instead_of_claiming_solved(production_human_loop):
    loop, _ = production_human_loop
    session = _session(make_page(MATH_HTML, cleared=False))
    await _finish(loop, await _escalated(loop, session))


@pytest.mark.asyncio
async def test_page_url_change_after_submit_counts_as_cleared(production_human_loop):
    loop, _ = production_human_loop
    page = make_page(MATH_HTML, cleared=False)  # evaluate still reports the widget present
    page.fill.side_effect = lambda *args: setattr(page, "url", PAGE_URL + "next")
    assert await sf.solve_or_escalate(_session(page), PAGE_URL) is True
    assert loop.get_pending_captchas() == {}


@pytest.mark.asyncio
async def test_detect_failure_escalates_as_unknown_and_logs(production_human_loop):
    loop, _ = production_human_loop
    page = make_page(TEXT_HTML)
    page.content = AsyncMock(side_effect=RuntimeError("page gone"))
    session = _session(page)
    with patch.object(sf.logger, "warning") as warn:
        captcha_id = await _escalated(loop, session)
    assert warn.call_args.kwargs.get("exc_info") is True
    assert loop.get_pending_captchas()[captcha_id]["captcha_type"] == "unknown"
    await _finish(loop, captcha_id)


@pytest.mark.asyncio
async def test_cancel_escalation_cancels_task_and_empties_pending(production_human_loop):
    loop, _ = production_human_loop
    session = _session(make_page(TEXT_HTML))
    await _escalated(loop, session)
    task = sf._escalations[SID]
    sf.cancel_escalation(SID)
    await wait_until(task.done)
    assert task.cancelled()
    assert loop.get_pending_captchas() == {}


def test_cancel_escalation_without_a_live_task_is_a_noop():
    sf.cancel_escalation("no-such-session")


@pytest.mark.asyncio
async def test_escalation_error_is_logged_with_exc_info_and_resets_session():
    session = _session(make_page(TEXT_HTML))
    boom = MagicMock()
    boom.request_human_intervention = AsyncMock(side_effect=RuntimeError("boom"))
    with patch.object(sf, "get_captcha_human_loop", return_value=boom), patch.object(sf.logger, "error") as err:
        await sf.solve_or_escalate(session, PAGE_URL)
        with pytest.raises(RuntimeError):
            await sf._escalations[SID]
        await wait_until(lambda: SID not in sf._escalations)
    assert err.call_args.kwargs.get("exc_info") is not None
    assert session.interaction_required is False


@pytest.mark.asyncio
async def test_escalation_that_found_no_session_counts_as_unsolved_without_raising():
    done = asyncio.get_running_loop().create_future()
    done.set_result(None)  # _run_escalation returns None when the weakref'd session is already gone
    assert sf._escalation_outcome("gone", done) is False
