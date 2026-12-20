# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the solve-first CAPTCHA step (#23522)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.browser import captcha_solve_first as sf
from agents.browser.captcha_solver import CaptchaSolverPipeline
from services.captcha_human_loop import CaptchaHumanLoop, CaptchaResolutionStatus

_MATH_HTML = "<form><div class='captcha'>What is 3 + 4 = ?</div><input name='captcha'></form>"
_RECAPTCHA_HTML = "<div class='g-recaptcha' data-sitekey='k'></div>"


def _page(html: str, *, cleared: bool = True) -> MagicMock:
    page = MagicMock()
    page.url = "https://example.com/"
    page.content = AsyncMock(return_value=html)
    page.evaluate = AsyncMock(return_value=not cleared)
    page.query_selector = AsyncMock(return_value=object())
    page.fill = AsyncMock()
    page.keyboard.press = AsyncMock()
    page.screenshot = AsyncMock(return_value=b"png")
    return page


def _session(page: MagicMock) -> SimpleNamespace:
    return SimpleNamespace(
        session_id="s-test", page=page, interaction_required=True, interaction_message="m", status="waiting_for_user"
    )


@pytest.fixture(autouse=True)
def _fast_verify(monkeypatch):
    monkeypatch.setattr(sf, "VERIFY_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(sf, "VERIFY_ATTEMPTS", 2)
    sf._escalations.clear()


@pytest.fixture
def human_loop(monkeypatch):
    loop = CaptchaHumanLoop(timeout_seconds=5.0, enable_auto_solve=False)
    monkeypatch.setattr(sf, "get_captcha_human_loop", lambda: loop)
    monkeypatch.setattr("services.captcha_human_loop.publish_event", AsyncMock())
    return loop


def test_agent_solve_step_is_the_one_pipeline():
    assert issubclass(sf.AgentSolveStep, CaptchaSolverPipeline)


@pytest.mark.asyncio
async def test_solved_math_fills_answer_and_creates_no_pending_entry(human_loop):
    page = _page(_MATH_HTML)
    session = _session(page)
    assert await sf.solve_or_escalate(session, page.url) is True
    page.fill.assert_awaited_once()
    assert page.fill.await_args.args[1] == "7"
    assert human_loop.get_pending_captchas() == {}
    assert sf._escalations == {}


@pytest.mark.asyncio
async def test_unsolved_captcha_creates_exactly_one_pending_entry(human_loop):
    page = _page(_RECAPTCHA_HTML)
    session = _session(page)
    assert await sf.solve_or_escalate(session, page.url) is False
    await asyncio.sleep(0.05)
    assert await sf.solve_or_escalate(session, page.url) is False  # repeat navigation: still one entry
    await asyncio.sleep(0.05)
    pending = human_loop.get_pending_captchas()
    assert len(pending) == 1
    page.fill.assert_not_awaited()
    await human_loop.mark_captcha_resolved(next(iter(pending)), CaptchaResolutionStatus.SOLVED)
    await sf._escalations["s-test"]


@pytest.mark.asyncio
async def test_escalation_does_not_block_the_caller(human_loop):
    page = _page(_RECAPTCHA_HTML)
    result = await asyncio.wait_for(sf.solve_or_escalate(_session(page), page.url), timeout=2.0)
    assert result is False
    assert not sf._escalations["s-test"].done()
    await asyncio.sleep(0.05)
    await human_loop.mark_captcha_resolved(next(iter(human_loop.get_pending_captchas())))
    await sf._escalations["s-test"]


@pytest.mark.asyncio
async def test_skip_resets_session_interaction_state(human_loop):
    page = _page(_RECAPTCHA_HTML)
    session = _session(page)
    await sf.solve_or_escalate(session, page.url)
    await asyncio.sleep(0.05)
    task = sf._escalations["s-test"]
    captcha_id = next(iter(human_loop.get_pending_captchas()))
    await human_loop.mark_captcha_resolved(captcha_id, CaptchaResolutionStatus.SKIPPED)
    await task
    await asyncio.sleep(0)
    assert session.interaction_required is False
    assert session.status == "active"


@pytest.mark.asyncio
async def test_user_solve_leaves_session_state_alone(human_loop):
    page = _page(_RECAPTCHA_HTML)
    session = _session(page)
    await sf.solve_or_escalate(session, page.url)
    await asyncio.sleep(0.05)
    task = sf._escalations["s-test"]
    captcha_id = next(iter(human_loop.get_pending_captchas()))
    await human_loop.mark_captcha_resolved(captcha_id, CaptchaResolutionStatus.SOLVED)
    await task
    await asyncio.sleep(0)
    assert session.interaction_required is True


@pytest.mark.asyncio
async def test_failed_verify_escalates_instead_of_claiming_solved(human_loop):
    page = _page(_MATH_HTML, cleared=False)
    session = _session(page)
    assert await sf.solve_or_escalate(session, page.url) is False
    await asyncio.sleep(0.05)
    assert len(human_loop.get_pending_captchas()) == 1
    await human_loop.mark_captcha_resolved(next(iter(human_loop.get_pending_captchas())))
    await sf._escalations["s-test"]


@pytest.mark.asyncio
async def test_escalation_error_is_logged_with_exc_info_and_resets_session():
    session = _session(_page(_RECAPTCHA_HTML))
    boom = MagicMock()
    boom.request_human_intervention = AsyncMock(side_effect=RuntimeError("boom"))
    with patch.object(sf, "get_captcha_human_loop", return_value=boom), patch.object(sf.logger, "error") as err:
        await sf.solve_or_escalate(session, "https://example.com/")
        with pytest.raises(RuntimeError):
            await sf._escalations["s-test"]
        await asyncio.sleep(0)
    assert err.call_args.kwargs.get("exc_info") is not None
    assert session.interaction_required is False
