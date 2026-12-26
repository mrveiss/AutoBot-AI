# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The LLM settings Test button uses a saved provider's stored key, and only at its stored endpoint (#17845).

The settings page never receives a stored key, so a saved provider is tested with an empty one. The route then
takes the key from the vault. It needs only the read permission, so the key must never go to an endpoint the
request chose. Also here: the settings view says whether a key is stored, and that flag is never persisted (#17858).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_llm_config_round_trip_17826 import (  # noqa: E402,F401  (fixtures)
    _PATH,
    _REF_NAME,
    _Db,
    _seed,
    client_for,
    slm,
    vault,
)

_SAVED_URL = "https://saved.example.com/v1"
_OTHER_URL = "https://other.example.com/v1"
_STORED_VALUE = f"sk-{_REF_NAME}"  # what ``_seed`` seals


class _Outbound:
    """Stands in for ``httpx.AsyncClient``: records each request the route sends and answers 200."""

    sent: list[tuple[str, dict]] = []

    def __init__(self, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def get(self, url: str, headers: dict | None = None):
        self.sent.append((url, headers or {}))
        return SimpleNamespace(status_code=200)


@pytest.fixture()
def outbound(client_for, monkeypatch):  # noqa: F811
    monkeypatch.setattr(_Outbound, "sent", [])
    route_config = sys.modules["_llm_config_under_test_17826"]._ssot_config
    monkeypatch.setattr(route_config, "timeout", SimpleNamespace(http=1), raising=False)
    return _Outbound.sent


def _db(**entry) -> _Db:
    return _Db({"llm_providers": json.dumps([{"name": "openai", "enabled": True, "endpoint": _SAVED_URL, **entry}])})


def _test(client, **request) -> dict:
    # Patched here, not in the fixture: conftest.py puts its network guard on ``httpx`` after the fixtures ran.
    with patch.object(httpx, "AsyncClient", _Outbound):
        answer = client.post(f"{_PATH}/test", json=request)
    assert answer.status_code == 200, answer.text
    assert _STORED_VALUE not in answer.text
    return answer.json()


@pytest.mark.parametrize("endpoint", [_SAVED_URL, ""], ids=["as the page sends it", "no endpoint"])
def test_a_saved_provider_uses_its_stored_key_and_endpoint(client_for, slm, outbound, endpoint):  # noqa: F811
    _seed(slm, _REF_NAME)
    result = _test(client_for(_db(api_key_ref=_REF_NAME)), provider="openai", endpoint=endpoint)
    assert result["success"] is True
    assert outbound == [(f"{_SAVED_URL}/models", {"Authorization": f"Bearer {_STORED_VALUE}"})]


@pytest.mark.parametrize("saved", [_SAVED_URL, ""], ids=["another endpoint is stored", "no endpoint is stored"])
def test_a_stored_key_is_never_sent_to_an_endpoint_the_request_chose(client_for, slm, outbound, saved):  # noqa: F811
    _seed(slm, _REF_NAME)
    client = client_for(_db(api_key_ref=_REF_NAME, endpoint=saved))
    result = _test(client, provider="openai", endpoint=_OTHER_URL)
    assert result["success"] is False and "Save the provider first" in result["message"]
    assert outbound == []


def test_a_stored_key_that_cannot_be_read_is_a_failed_test_and_nothing_is_sent(
    client_for, slm, outbound, monkeypatch  # noqa: F811
):
    def _undecryptable(_value):
        raise ValueError("Decryption failed")

    monkeypatch.setattr(sys.modules["services.encryption"], "decrypt_data", _undecryptable)
    client = client_for(_db(api_key="stale-ciphertext"))  # pragma: allowlist secret
    result = _test(client, provider="openai", endpoint=_SAVED_URL)
    assert result["success"] is False and "could not be read" in result["message"]
    assert outbound == []


def test_a_vault_that_cannot_open_the_key_is_a_503_and_nothing_is_sent(
    client_for, slm, outbound, monkeypatch  # noqa: F811
):
    _seed(slm, _REF_NAME)
    monkeypatch.setattr(slm.module, "vault_readable", lambda: False)
    client = client_for(_db(api_key_ref=_REF_NAME))
    answer = client.post(f"{_PATH}/test", json={"provider": "openai", "endpoint": _SAVED_URL})
    assert answer.status_code == 503, answer.text
    assert outbound == []


@pytest.mark.parametrize("typed", ["", "sk-typed-0002"], ids=["no key", "key entered again"])
def test_a_new_endpoint_needs_the_key_entered_again(client_for, slm, typed):  # noqa: F811
    _seed(slm, _REF_NAME)
    db = _db(api_key_ref=_REF_NAME)
    client = client_for(db)
    body = client.get(_PATH).json()["config"]
    body["providers"][0].update(endpoint=_OTHER_URL, api_key=typed)

    put = client.put(_PATH, json=body)

    assert put.status_code == (200 if typed else 409), put.text
    assert db.stored()["openai"]["endpoint"] == (_OTHER_URL if typed else _SAVED_URL)


@pytest.mark.parametrize("name", ["openai", "not-saved"])
def test_a_key_in_the_request_goes_to_the_requests_endpoint(client_for, slm, outbound, name):  # noqa: F811
    _seed(slm, _REF_NAME)
    typed = "sk-typed-0001"  # pragma: allowlist secret
    client = client_for(_db(api_key_ref=_REF_NAME))
    assert _test(client, provider=name, endpoint=_OTHER_URL, api_key=typed)["success"] is True
    assert outbound == [(f"{_OTHER_URL}/models", {"Authorization": f"Bearer {typed}"})]


def test_a_provider_without_any_key_is_tested_without_one(client_for, slm, outbound):  # noqa: F811
    assert _test(client_for(_db()), provider="openai", endpoint=_OTHER_URL)["success"] is True
    assert outbound == [(f"{_OTHER_URL}/models", {})]


@pytest.mark.parametrize("entry", [{}, {"api_key_ref": _REF_NAME}], ids=["no key", "a key"])
def test_the_view_says_whether_a_key_is_stored_and_never_saves_it(client_for, slm, entry):  # noqa: F811
    db = _db(**entry)
    client = client_for(db)
    body = client.get(_PATH).json()["config"]
    assert body["providers"][0]["api_key_set"] is bool(entry)

    body["providers"][0]["api_key_set"] = not entry  # a client's own claim is ignored
    put = client.put(_PATH, json=body)

    assert put.status_code == 200, put.text
    assert put.json()["config"]["providers"][0]["api_key_set"] is bool(entry)
    assert "api_key_set" not in db.stored()["openai"]
