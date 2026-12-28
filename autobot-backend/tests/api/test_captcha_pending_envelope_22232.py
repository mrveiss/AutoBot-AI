# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""GET /captcha/pending returns the declared DataResponse envelope with typed entries (#22232)."""

import asyncio
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.captcha as captcha_api
from services.captcha_human_loop import CaptchaHumanLoop, CaptchaResolutionStatus
from services.captcha_pending_details import PendingCaptchaDetails

_URL = "https://example.test/login"
_TIMEOUT = 90.0


@pytest.fixture
def service(monkeypatch):
    """A service with isolated class-level tracking, so no other test's CAPTCHAs leak in."""
    for name in ("_pending_resolutions", "_resolution_results"):
        monkeypatch.setattr(CaptchaHumanLoop, name, {})
    monkeypatch.setattr(CaptchaHumanLoop, "_pending_details", PendingCaptchaDetails())
    return CaptchaHumanLoop(timeout_seconds=_TIMEOUT)


@pytest.fixture
def client(service, monkeypatch):
    monkeypatch.setattr(captcha_api, "get_captcha_human_loop", lambda: service)
    app = FastAPI()
    app.include_router(captcha_api.router, prefix="/api")
    app.dependency_overrides[captcha_api.get_current_user] = lambda: {"username": "u", "role": "user"}
    return TestClient(app)


def _register(service: CaptchaHumanLoop, captcha_id: str) -> None:
    async def _noop(**_kwargs) -> None:
        return None

    service._notify_captcha_detected = _noop
    asyncio.run(service._setup_human_intervention(captcha_id, _URL, "recaptcha", ""))


def test_pending_returns_the_data_response_envelope(client, service) -> None:
    _register(service, "abc")

    body = client.get("/api/captcha/pending").json()

    assert body["success"] is True
    assert body["data"]["count"] == 1
    assert set(body["data"]["pending_captchas"]) == {"abc"}


def test_each_pending_entry_carries_status_url_type_and_expiry(client, service) -> None:
    _register(service, "abc")

    entry = client.get("/api/captcha/pending").json()["data"]["pending_captchas"]["abc"]

    assert entry["status"] == CaptchaResolutionStatus.PENDING.value
    assert entry["url"] == _URL
    assert entry["captcha_type"] == "recaptcha"
    assert entry["timeout_seconds"] == _TIMEOUT
    assert entry["expires_at"]


def test_nothing_pending_is_an_empty_mapping(client) -> None:
    data = client.get("/api/captcha/pending").json()["data"]

    assert data["pending_captchas"] == {}
    assert data["count"] == 0


def test_cleanup_drops_the_entry_details(service) -> None:
    _register(service, "abc")

    service._cleanup_captcha_tracking("abc")

    assert service.get_pending_captchas() == {}
    assert service._pending_details.entries(["abc"], {})["abc"]["url"] == ""


def test_a_slow_notification_does_not_shorten_the_advertised_window(service, monkeypatch) -> None:
    """The advertised expiry and the wait share ONE deadline, fixed before the notification runs."""
    import services.captcha_pending_details as details_module

    now = [details_module.now_utc()]
    monkeypatch.setattr(details_module, "now_utc", lambda: now[0])
    start = now[0]

    async def _slow_notify(**_kwargs) -> None:
        now[0] += timedelta(seconds=30)

    service._notify_captcha_detected = _slow_notify
    asyncio.run(service._setup_human_intervention("abc", _URL, "recaptcha", ""))

    expires_at = service._pending_details._details["abc"]["expires_at"]
    assert expires_at == start + timedelta(seconds=_TIMEOUT)
    assert service._pending_details.remaining_seconds("abc", _TIMEOUT) == _TIMEOUT - 30


def test_remaining_time_is_zero_past_the_deadline_and_default_when_unregistered(service, monkeypatch) -> None:
    import services.captcha_pending_details as details_module

    now = [details_module.now_utc()]
    monkeypatch.setattr(details_module, "now_utc", lambda: now[0])
    _register(service, "abc")
    now[0] += timedelta(seconds=_TIMEOUT + 5)

    assert service._pending_details.remaining_seconds("abc", _TIMEOUT) == 0.0
    assert service._pending_details.remaining_seconds("nope", _TIMEOUT) == _TIMEOUT


def test_a_resolution_accepted_before_the_deadline_survives_a_slow_notification(service, monkeypatch) -> None:
    """The user resolved in time but delivery crossed the deadline: the wait reports SOLVED, not TIMEOUT."""
    import services.captcha_pending_details as details_module

    now = [details_module.now_utc()]
    monkeypatch.setattr(details_module, "now_utc", lambda: now[0])
    _register(service, "abc")
    service._resolution_results["abc"] = CaptchaResolutionStatus.SOLVED
    event = service._pending_resolutions["abc"]
    event.set()
    now[0] += timedelta(seconds=_TIMEOUT + 5)

    status, success = asyncio.run(service._wait_for_human_resolution("abc", _URL, event))

    assert (status, success) == (CaptchaResolutionStatus.SOLVED, True)


def test_the_live_detected_event_carries_the_shared_deadline(service, monkeypatch) -> None:
    import services.captcha_human_loop as loop_module

    published: list[dict] = []

    async def _capture(_channel, event_type, payload, **_kwargs) -> None:
        if event_type == "captcha_detected":
            published.append(payload)

    monkeypatch.setattr(loop_module, "publish_event", _capture)
    asyncio.run(service._setup_human_intervention("abc", _URL, "recaptcha", ""))

    assert published[0]["expires_at"] == service._pending_details.expires_at_iso("abc")
    assert published[0]["timeout_seconds"] == _TIMEOUT
