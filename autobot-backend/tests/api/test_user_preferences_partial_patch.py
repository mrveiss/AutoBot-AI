# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""PATCH /users/me/preferences is truly partial; ui_mode/ui_start/theme_variant (#18240)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pydantic
import pytest

from api.users import UserPreferences, get_user_preferences, update_user_preferences

_USER = {"user_id": "u-partial"}


def _fake_redis():
    store: dict[str, str] = {}

    async def _set(key, value):
        store[key] = value

    async def _get(key):
        return store.get(key)

    async def _delete(key):
        store.pop(key, None)

    client = AsyncMock()
    client.delete.side_effect = _delete
    client.set.side_effect = _set
    client.get.side_effect = _get
    return client, store


async def _patch(body: dict, client):
    prefs = UserPreferences(**body)
    with patch("api.users.get_async_redis_client", new=AsyncMock(return_value=client)):
        res = await update_user_preferences(prefs, MagicMock(), _USER)
    return res.data.preferences


@pytest.mark.asyncio
async def test_omitted_field_keeps_stored_value_but_sent_field_changes():
    client, store = _fake_redis()
    await _patch({"theme": "dark", "ui_mode": "minimal"}, client)
    # Contrast pair: omitting ui_mode leaves it; sending it changes it.
    omitted = await _patch({"font_size": "large"}, client)
    assert omitted.ui_mode == "minimal" and omitted.theme == "dark"
    assert omitted.font_size == "large"
    sent = await _patch({"ui_mode": "full"}, client)
    assert sent.ui_mode == "full" and sent.theme == "dark"
    assert store["user:u-partial:preferences:ui_mode"] == "full"


@pytest.mark.asyncio
async def test_empty_patch_writes_nothing():
    client, _ = _fake_redis()
    await _patch({}, client)
    client.set.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_returns_defaults_when_unset():
    client, _ = _fake_redis()
    with patch("api.users.get_async_redis_client", new=AsyncMock(return_value=client)):
        res = await get_user_preferences(MagicMock(), _USER)
    p = res.data.preferences
    assert (p.ui_mode, p.ui_start, p.theme_variant) == ("full", "last", "default")


@pytest.mark.parametrize(
    "field,value",
    [
        ("ui_mode", "minimal"),
        ("ui_mode", "full"),
        ("ui_start", "last"),
        ("ui_start", "minimal"),
        ("theme_variant", "default"),
        ("theme_variant", "ember-2_x"),
        ("theme_variant", "a" * 63),
    ],
)
def test_new_fields_accept_good(field, value):
    assert getattr(UserPreferences(**{field: value}), field) == value


@pytest.mark.parametrize(
    "field,value",
    [
        ("ui_mode", "last"),
        ("ui_mode", "full\n"),
        ("ui_mode", ""),
        ("ui_start", "other"),
        ("ui_start", "last\n"),
        ("theme_variant", "default\n"),
        ("theme_variant", "Ember"),
        ("theme_variant", "-x"),
        ("theme_variant", "../x"),
        ("theme_variant", "a" * 64),
        ("theme_variant", ""),
    ],
)
def test_new_fields_reject_bad(field, value):
    with pytest.raises(pydantic.ValidationError):
        UserPreferences(**{field: value})


# --- HTTP-level: the real route, 422 validation and the auth dependency ---------

_URL = "/api/users/me/preferences"


def _http_app(authenticated: bool = True):
    from fastapi import FastAPI

    from api import users as users_api
    from auth_middleware import get_current_user

    app = FastAPI()
    app.include_router(users_api.router, prefix="/api")
    if authenticated:
        app.dependency_overrides[get_current_user] = lambda: _USER
    return app


def _http_client(app, redis_client):
    from fastapi.testclient import TestClient

    return TestClient(app), patch("api.users.get_async_redis_client", new=AsyncMock(return_value=redis_client))


@pytest.mark.parametrize("field", ["ui_mode", "theme"])
def test_http_explicit_null_is_422_and_stored_value_unchanged(field):
    client, store = _fake_redis()
    store[f"user:u-partial:preferences:{field}"] = "minimal" if field == "ui_mode" else "dark"
    before = dict(store)
    tc, redis_patch = _http_client(_http_app(), client)
    with redis_patch:
        res = tc.patch(_URL, json={field: None})
    assert res.status_code == 422
    assert store == before
    client.set.assert_not_awaited()


def test_http_unauthenticated_is_401_and_writes_nothing(real_auth_middleware, monkeypatch):
    """Judged with the REAL get_current_user (the conftest stub always admits)."""
    from types import SimpleNamespace

    from api import users as users_api

    async def _no_token(_request):
        return None

    middleware = SimpleNamespace(
        get_user_from_request=lambda _request: None,
        _extract_user_from_run_jwt=_no_token,
        _extract_user_from_device_jwt=_no_token,
    )
    monkeypatch.setattr(real_auth_middleware, "get_auth_middleware", lambda: middleware)
    app = _http_app(authenticated=False)
    app.dependency_overrides[users_api.get_current_user] = real_auth_middleware.get_current_user
    client, store = _fake_redis()
    tc, redis_patch = _http_client(app, client)
    with redis_patch:
        res = tc.patch(_URL, json={"ui_mode": "minimal"})
    assert res.status_code == 401
    assert store == {}
    client.set.assert_not_awaited()


def test_http_happy_path_returns_merged_full_preferences():
    client, store = _fake_redis()
    store["user:u-partial:preferences:theme"] = "dark"
    tc, redis_patch = _http_client(_http_app(), client)
    with redis_patch:
        res = tc.patch(_URL, json={"ui_mode": "minimal"})
    assert res.status_code == 200
    prefs = res.json()["data"]["preferences"]
    assert prefs["ui_mode"] == "minimal" and prefs["theme"] == "dark"
    assert prefs["font_size"] == "medium" and prefs["ui_start"] == "last"
    assert store["user:u-partial:preferences:ui_mode"] == "minimal"


# --- ui_language (#24362) -------------------------------------------------------


def test_http_ui_language_is_null_until_chosen_then_kept_per_person():
    client, store = _fake_redis()
    app = _http_app()
    tc, redis_patch = _http_client(app, client)
    with redis_patch:
        never = tc.get(_URL).json()["data"]["preferences"]
        tc.patch(_URL, json={"ui_language": "lv"})
        other = tc.patch(_URL, json={"theme": "dark"}).json()["data"]["preferences"]
    assert never["ui_language"] is None
    assert other["ui_language"] == "lv"  # an appearance save leaves it alone
    assert store["user:u-partial:preferences:ui_language"] == "lv"


def test_http_ui_language_null_forgets_the_choice():
    client, store = _fake_redis()
    store["user:u-partial:preferences:ui_language"] = "de"
    tc, redis_patch = _http_client(_http_app(), client)
    with redis_patch:
        res = tc.patch(_URL, json={"ui_language": None})
    assert res.status_code == 200
    assert res.json()["data"]["preferences"]["ui_language"] is None
    assert "user:u-partial:preferences:ui_language" not in store


@pytest.mark.parametrize("value", ["xx", "de\n", "", "DE"])
def test_ui_language_rejects_a_language_the_app_does_not_offer(value):
    with pytest.raises(pydantic.ValidationError):
        UserPreferences(ui_language=value)


def test_http_unknown_stored_ui_language_reads_as_never_chosen():
    client, store = _fake_redis()
    store["user:u-partial:preferences:ui_language"] = "xx"
    store["user:u-partial:preferences:theme"] = "dark"
    tc, redis_patch = _http_client(_http_app(), client)
    with redis_patch:
        prefs = tc.get(_URL).json()["data"]["preferences"]
    assert prefs["ui_language"] is None and prefs["theme"] == "dark"
