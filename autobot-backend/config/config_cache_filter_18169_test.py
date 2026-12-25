#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The config cache returns what it stored as THE config, so it masks credentials and nothing else (#18169).

``_load_from_redis_cache`` does not re-merge from disk: a setting masked on the way in is
``[REDACTED]`` on the way out.  The policy is ``MatchPolicy.CONFIG_VALUE``, which masks exactly what the
retired private list masked (substring of password, passwd, pwd, secret, api_key, apikey, token,
credential, auth on the lowercased name).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER
from config.async_ops import AsyncOperationsMixin

# Every pattern of the retired list, in the shapes real config keys take (case, hyphen, nesting prefix).
_RETIRED_MASKED_KEYS = [
    "password",
    "db_password",
    "passwd",
    "pwd",
    "secret",
    "client_secret",
    "api_key",
    "openai_api_key",
    "apikey",
    "API_KEY",
    "token",
    "access_token",
    "tokens_issued",
    "credential",
    "credentials_file",
    "auth",
    "x_auth",
    "authorization_header",
    "oauth_client",
]
# One placeholder for every masked value: no secret-shaped literal sits beside a credential key (#18169).
_SAMPLE_VALUE = "placeholder-value"
# Ordinary settings BROAD would have masked on a cache round trip (the regression this test pins).
_ORDINARY_KEYS = ["ssl_cert_path", "keybindings", "seed", "primary_key", "bypass_proxy", "salt_master", "dsn_name"]


class _Cache(AsyncOperationsMixin):
    def __init__(self) -> None:
        self.settings = SimpleNamespace(use_redis_cache=True, redis_key_prefix="cfg:", config_cache_ttl=60)


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict = {}

    async def set(self, key, value, ex=None) -> None:
        self.store[key] = value

    async def get(self, key):
        return self.store.get(key)


@pytest.fixture
def cache_roundtrip(monkeypatch):
    fake = _FakeRedis()
    monkeypatch.setattr("autobot_shared.redis_client.get_async_redis_client", AsyncMock(return_value=fake))
    cache = _Cache()

    async def roundtrip(data: dict) -> dict:
        await cache._save_to_redis_cache("main", data)
        return await cache._load_from_redis_cache("main")

    return roundtrip


@pytest.mark.asyncio
async def test_ordinary_settings_survive_the_cache_round_trip(cache_roundtrip) -> None:
    data = {key: f"value-of-{key}" for key in _ORDINARY_KEYS}
    data["nested"] = {"ssl_cert_path": "/etc/ssl/cert.pem", "keybindings": {"save": "ctrl+s"}, "seed": 42}
    assert await cache_roundtrip(data) == data


@pytest.mark.asyncio
async def test_every_key_the_retired_list_masked_is_still_masked(cache_roundtrip) -> None:
    data = {key: _SAMPLE_VALUE for key in _RETIRED_MASKED_KEYS}
    data["nested"] = [{"db_password": _SAMPLE_VALUE}, {"api-key": _SAMPLE_VALUE}]
    loaded = await cache_roundtrip(data)
    assert {k: v for k, v in loaded.items() if k != "nested"} == {k: REDACTED_PLACEHOLDER for k in _RETIRED_MASKED_KEYS}
    assert loaded["nested"] == [{"db_password": REDACTED_PLACEHOLDER}, {"api-key": REDACTED_PLACEHOLDER}]
