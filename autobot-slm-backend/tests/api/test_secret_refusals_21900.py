# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A refused secret request answers a fixed code and text; the names are in the log only (#21900, #21734)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from _slm_secrets_route_loader import load_secrets_route  # tests/ is on sys.path via tests/conftest.py
from fastapi import HTTPException

from autobot_shared.http_refusal import REFUSAL_TEXT
from testkit.fake_async_session import FakeAsyncSession

_KEY = "billing_gateway_login"
_ROLE = "tts-worker"
_USER = {"sub": "admin-1"}
_routes = load_secrets_route("_secrets_refusals_21900_test")


def _db(rows=()) -> FakeAsyncSession:
    return FakeAsyncSession(default_result=list(rows))


def _create():
    return _routes.create_secret(_routes.SecretCreate(key=_KEY, value="v-0123456789"), _db(), _USER)


def _create_existing(monkeypatch):
    monkeypatch.setattr(_routes, "_entry_for", AsyncMock(return_value=object()))
    return _create()


def _create_the_bootstrap_key(monkeypatch):
    monkeypatch.setattr(_routes, "IRREDUCIBLE_KEYS", frozenset({_KEY}))
    return _create()


def _read_a_missing_one(monkeypatch):
    monkeypatch.setattr(_routes, "_entry_for", AsyncMock(return_value=None))
    return _routes.get_secret(_KEY, _db(), _USER)


def _apply_without_a_mapping(monkeypatch):
    monkeypatch.setattr(_routes, "_SECRET_TO_DEPENDENT_ROLES", {})
    return _routes.apply_secret(_routes.ApplySecretsRequest(key=_KEY), _db(), _USER)


def _apply_without_a_node(monkeypatch):
    monkeypatch.setattr(_routes, "_SECRET_TO_DEPENDENT_ROLES", {_KEY: [_ROLE]})
    return _routes.apply_secret(_routes.ApplySecretsRequest(key=_KEY), _db([("node-1", ["backend"])]), _USER)


@pytest.mark.parametrize(
    "request_it, status_code, code, logged",
    [
        (_create_existing, 409, "secret_exists", [_KEY]),
        (_create_the_bootstrap_key, 409, "secret_set_in_configuration", [_KEY]),
        (_read_a_missing_one, 404, "secret_not_found", [_KEY]),
        (_apply_without_a_mapping, 422, "secret_not_applicable", [_KEY]),
        (_apply_without_a_node, 404, "no_node_uses_secret", [_KEY, _ROLE]),
    ],
)
def test_the_body_is_fixed_and_the_names_are_logged(monkeypatch, caplog, request_it, status_code, code, logged):
    with pytest.raises(HTTPException) as refused:
        asyncio.run(request_it(monkeypatch))

    assert refused.value.status_code == status_code
    assert refused.value.detail == {"code": code, "message": REFUSAL_TEXT[status_code]}
    assert _KEY not in str(refused.value.detail) and _ROLE not in str(refused.value.detail)
    assert all(name in caplog.text for name in logged)


def test_a_line_break_in_a_key_cannot_forge_a_log_line(caplog):
    _routes._refused(404, "secret_not_found", ["a\nERROR forged"])

    assert len(caplog.records) == 1 and "\n" not in caplog.records[0].getMessage()


def test_a_long_list_of_keys_is_logged_whole(caplog):
    """The log helper cuts a long text, so each key is made safe on its own."""
    keys = [f"{_KEY}_{number:03d}" for number in range(60)]

    _routes._refused(409, "rotation_not_abortable", keys)

    logged = caplog.records[0].getMessage()
    assert "60 keys" in logged and all(key in logged for key in keys)
