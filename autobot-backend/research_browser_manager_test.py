# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Hostile-path tests for research_browser_manager's DNS-rebind mitigation (#13018).

Playwright performs its own DNS resolution inside page.goto(); an earlier SSRF
check by a caller (e.g. content_reach.ensure_public_url) can be stale by the
time Playwright actually connects. ``ResearchBrowserSession.navigate_to`` now
re-validates immediately before page.goto as a compensating control (narrows,
does not close, the TOCTOU window — see the module docstring in
research_browser_manager.py).

The DNS-mocking technique (patching ``autobot_shared.url_safety.socket.getaddrinfo``)
mirrors ``api/tests/test_provider_auth_ssrf.py`` / PR #13020's
``tests/content_reach/test_http_pinned_get.py`` — it exercises the REAL
``is_public_url_async`` guard rather than mocking the guard away.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.browser import captcha_solve_first as sf
from agents.browser.captcha_test_support import (
    TEXT_HTML,
    cancel_escalations,
    install_production_loop,
    wait_until,
)
from research_browser_manager import ResearchBrowserManager, ResearchBrowserSession

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_session_with_page() -> ResearchBrowserSession:
    """Build a session with a mock Playwright page (no real browser)."""
    session = ResearchBrowserSession(session_id="s1", conversation_id="c1")
    session.page = MagicMock()
    session.page.goto = AsyncMock()
    session.page.title = AsyncMock(return_value="Title")
    session.page.content = AsyncMock(return_value="<html></html>")
    session.page.evaluate = AsyncMock(return_value=None)
    return session


def _dns(ip: str):
    """Return a patch context targeting the real getaddrinfo used by is_public_url_async."""
    fake_infos = [(2, 1, 6, "", (ip, 0))]
    return patch("autobot_shared.url_safety.socket.getaddrinfo", return_value=fake_infos)


# ---------------------------------------------------------------------------
# navigate_to — blocked cases: page.goto must NEVER be called
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_navigate_to_blocks_private_ip_no_goto_call():
    session = _make_session_with_page()
    with _dns("10.0.0.5"):
        result = await session.navigate_to("https://internal.example/")
    assert result["success"] is False
    assert result["blocked_by_guard"] is True
    session.page.goto.assert_not_called()


@pytest.mark.asyncio
async def test_navigate_to_blocks_loopback_no_goto_call():
    session = _make_session_with_page()
    with _dns("127.0.0.1"):
        result = await session.navigate_to("https://loopback.example/")
    assert result["success"] is False
    assert result["blocked_by_guard"] is True
    session.page.goto.assert_not_called()


@pytest.mark.asyncio
async def test_navigate_to_blocks_link_local_metadata_no_goto_call():
    """169.254.169.254 — cloud-metadata endpoint must be blocked."""
    session = _make_session_with_page()
    with _dns("169.254.169.254"):
        result = await session.navigate_to("https://metadata.example/")
    assert result["success"] is False
    assert result["blocked_by_guard"] is True
    session.page.goto.assert_not_called()


@pytest.mark.asyncio
async def test_navigate_to_blocks_dns_rebind_between_earlier_check_and_navigate():
    """A URL that passed an earlier (public) check but rebinds to a private
    address by the time navigate_to runs is still rejected — this is the
    exact vector #13018 documents: navigate_to re-checks independently of
    whatever the caller checked earlier."""
    session = _make_session_with_page()
    # Simulate: caller's earlier ensure_public_url check saw a public IP...
    with _dns("93.184.216.34"):
        from autobot_shared.url_safety import is_public_url_async

        assert await is_public_url_async("https://rebind.example/") is True
    # ...but by navigate_to time, DNS has rebound to a private address.
    with _dns("10.1.2.3"):
        result = await session.navigate_to("https://rebind.example/")
    assert result["success"] is False
    assert result["blocked_by_guard"] is True
    session.page.goto.assert_not_called()


# ---------------------------------------------------------------------------
# navigate_to — success case: a genuinely public address navigates normally
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_navigate_to_allows_public_ip_and_calls_goto():
    session = _make_session_with_page()
    with _dns("93.184.216.34"):
        result = await session.navigate_to("https://example.com/", wait_for_load=False)
    assert result["success"] is True
    assert "blocked_by_guard" not in result
    session.page.goto.assert_awaited_once()


# ---------------------------------------------------------------------------
# research_url() — a guard rejection must NOT fall through to the unguarded
# MHTML fallback (that fallback does its own raw page.goto with no re-check).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_research_url_returns_blocked_result_without_mhtml_fallback(monkeypatch):
    manager = ResearchBrowserManager()
    session = _make_session_with_page()

    async def _fake_get_or_create_session(conversation_id: str):
        return session

    monkeypatch.setattr(manager, "_get_or_create_session", _fake_get_or_create_session)

    fallback_mock = AsyncMock(side_effect=AssertionError("MHTML fallback must not run for a guard rejection"))
    monkeypatch.setattr(manager, "_try_mhtml_fallback", fallback_mock)

    with _dns("10.0.0.9"):
        result = await manager.research_url("c1", "https://internal.example/")

    assert result["success"] is False
    assert result["blocked_by_guard"] is True
    fallback_mock.assert_not_called()


@pytest.mark.asyncio
async def test_research_url_still_falls_back_on_natural_navigation_failure(monkeypatch):
    """Regression guard: a non-guard navigation failure must still reach the
    existing MHTML fallback path (#13018's gating must not swallow it)."""
    manager = ResearchBrowserManager()
    session = _make_session_with_page()
    session.page.goto = AsyncMock(side_effect=RuntimeError("net::ERR_CONNECTION_RESET"))

    async def _fake_get_or_create_session(conversation_id: str):
        return session

    monkeypatch.setattr(manager, "_get_or_create_session", _fake_get_or_create_session)

    fallback_mock = AsyncMock(return_value={"success": True, "status": "mhtml_fallback"})
    monkeypatch.setattr(manager, "_try_mhtml_fallback", fallback_mock)

    with _dns("93.184.216.34"):
        result = await manager.research_url("c1", "https://example.com/")

    fallback_mock.assert_awaited_once()
    assert result == {"success": True, "status": "mhtml_fallback"}


# ---------------------------------------------------------------------------
# CAPTCHA solve-first (#23522): the agent tries before the user is asked
# ---------------------------------------------------------------------------

_CAPTCHA_FLAG = {"type": "captcha", "message": "CAPTCHA detected - user interaction required"}


def _captcha_session() -> ResearchBrowserSession:
    session = _make_session_with_page()
    session.page.evaluate = AsyncMock(return_value=_CAPTCHA_FLAG)
    return session


@pytest.mark.asyncio
async def test_captcha_solved_agent_side_gives_no_interaction_response():
    session = _captcha_session()
    with patch("research_browser_manager.solve_or_escalate", AsyncMock(return_value=True)) as solve:
        result = await session._check_interaction_required("https://example.com/")
    solve.assert_awaited_once_with(session, "https://example.com/")
    assert result is None
    assert session.interaction_required is False


@pytest.mark.asyncio
async def test_captcha_unsolved_returns_interaction_required_after_solve_attempt(monkeypatch):
    manager = ResearchBrowserManager()
    session = _captcha_session()

    async def _session(conversation_id: str):
        return session

    monkeypatch.setattr(manager, "_get_or_create_session", _session)
    solver = AsyncMock(return_value=False)
    with _dns("93.184.216.34"), patch("research_browser_manager.solve_or_escalate", solver) as solve:
        result = await manager.research_url("c1", "https://example.com/", extract_content=False)
    solve.assert_awaited_once()
    assert result["status"] == "interaction_required"
    assert session.interaction_required is True


@pytest.mark.asyncio
async def test_non_captcha_interaction_skips_solve_step():
    session = _make_session_with_page()
    session.page.evaluate = AsyncMock(return_value={"type": "verification", "message": "press and hold"})
    with patch("research_browser_manager.solve_or_escalate", AsyncMock()) as solve:
        result = await session._check_interaction_required("https://example.com/")
    solve.assert_not_awaited()
    assert result["interaction_required"] is True


def test_detection_script_moved_and_carries_the_shared_selector_list():
    from research_browser_interaction import CAPTCHA_SELECTORS, JS_INTERACTION_DETECTION

    assert not hasattr(__import__("research_browser_manager"), "_JS_INTERACTION_DETECTION")
    assert "__CAPTCHA_SELECTORS__" not in JS_INTERACTION_DETECTION
    assert all(sel in JS_INTERACTION_DETECTION for sel in (".g-recaptcha", ".cf-challenge-form"))
    assert len(CAPTCHA_SELECTORS) == 7


@pytest.fixture
def production_human_loop(monkeypatch):
    yield install_production_loop(monkeypatch)
    cancel_escalations()


def _real_flow_session() -> ResearchBrowserSession:
    """A session whose page reports an unsolvable text CAPTCHA; nothing in the solve path is patched."""
    session = _make_session_with_page()
    session.page.url = "https://example.com/"
    session.page.content = AsyncMock(return_value=TEXT_HTML)
    session.page.screenshot = AsyncMock(return_value=b"png")
    session.page.query_selector = AsyncMock(return_value=None)

    async def _evaluate(script, *args):
        return _CAPTCHA_FLAG if script == "window.autobot_interaction_required" else True

    session.page.evaluate = AsyncMock(side_effect=_evaluate)
    return session


@pytest.mark.asyncio
async def test_unsolvable_captcha_end_to_end_gives_interaction_response_and_one_pending(
    production_human_loop, monkeypatch
):
    loop, ocr = production_human_loop
    monkeypatch.setattr("research_browser_manager.TimingConstants.STANDARD_DELAY", 0)
    manager = ResearchBrowserManager()
    session = _real_flow_session()

    async def _session(conversation_id: str):
        return session

    monkeypatch.setattr(manager, "_get_or_create_session", _session)
    with _dns("93.184.216.34"):
        result = await manager.research_url("c1", "https://example.com/", extract_content=False)
    assert result["status"] == "interaction_required"
    await wait_until(lambda: len(loop.get_pending_captchas()) == 1)
    ocr.assert_awaited_once()
    assert session.interaction_required is True


@pytest.mark.asyncio
async def test_closing_the_session_cancels_the_escalation_and_empties_pending(production_human_loop):
    loop, _ = production_human_loop
    session = _real_flow_session()
    session.page.close = AsyncMock()
    assert (await session._check_interaction_required("https://example.com/"))["interaction_required"] is True
    await wait_until(lambda: len(loop.get_pending_captchas()) == 1)
    task = sf._escalations[session.session_id]
    await session.close()
    await wait_until(task.done)
    assert task.cancelled()
    assert loop.get_pending_captchas() == {}
