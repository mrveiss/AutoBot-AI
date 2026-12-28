# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the Redis client shape used by telegram_bot_service (#19042).

``get_redis_client`` returns a sync client unless ``async_client=True``; awaiting
a sync client raises TypeError. The fake below mirrors that contract.
"""

import base64
import os
from unittest.mock import AsyncMock, MagicMock

import pytest

from services import telegram_bot_service as tbs


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict = {}

    async def get(self, key):
        return self.data.get(key)

    async def mset(self, values):
        self.data.update(values)


class SyncClient:
    """A sync client: not awaitable, as the real one."""


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()

    def fake_get_redis_client(async_client=False, **_kwargs):
        if not async_client:
            return SyncClient()

        async def _client():
            return fake

        return _client()

    monkeypatch.setattr(tbs, "get_redis_client", fake_get_redis_client)
    monkeypatch.setenv("AUTOBOT_SECRETS_ROOT_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())
    return fake


async def _store(webhook_secret=None, mode="webhook"):
    await tbs.store_telegram_config(tbs.seal_telegram_config("tok", "42", mode, webhook_secret))


@pytest.mark.asyncio
async def test_token_roundtrip_and_from_redis(redis):
    await _store()
    assert redis.data[tbs.TELEGRAM_BOT_TOKEN_KEY].startswith("enc:fe1.")  # #17981: sealed, bound
    assert await tbs.get_telegram_bot_token() == "tok"
    service = await tbs.TelegramBotService.from_redis()
    assert service.bot_token == "tok"


@pytest.mark.asyncio
async def test_webhook_secret_roundtrip(redis):
    await _store("sec")
    assert redis.data[tbs.TELEGRAM_WEBHOOK_SECRET_KEY].startswith("enc:fe1.")
    assert await tbs.get_telegram_webhook_secret() == "sec"


@pytest.mark.asyncio
async def test_without_a_new_webhook_the_stored_secret_stays_24100(redis):
    await _store("sec")
    await _store(mode="polling")
    assert await tbs.get_telegram_webhook_secret() == "sec"
    assert redis.data[tbs.TELEGRAM_INGEST_MODE_KEY] == "polling"


@pytest.mark.asyncio
async def test_bot_id_roundtrip(redis):
    await _store()
    assert await tbs.get_telegram_bot_id() == "42"


@pytest.mark.asyncio
async def test_a_token_moved_to_another_key_does_not_open_17981(redis):
    from autobot_shared.field_encryption import FieldDecryptionError

    await _store()
    redis.data[tbs.TELEGRAM_WEBHOOK_SECRET_KEY] = redis.data[tbs.TELEGRAM_BOT_TOKEN_KEY]
    with pytest.raises(FieldDecryptionError, match="telegram_webhook_secret"):
        await tbs.get_telegram_webhook_secret()


@pytest.mark.asyncio
async def test_a_pre_17981_token_still_reads(redis, monkeypatch):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = os.urandom(32)
    monkeypatch.setenv("AUTOBOT_FIELD_ENCRYPTION_KEY", base64.urlsafe_b64encode(key).decode())
    nonce = os.urandom(12)
    legacy = base64.urlsafe_b64encode(nonce + AESGCM(key).encrypt(nonce, b"old-tok", None)).decode()
    redis.data[tbs.TELEGRAM_BOT_TOKEN_KEY] = "enc:" + legacy
    assert await tbs.get_telegram_bot_token() == "old-tok"


@pytest.mark.asyncio
async def test_an_unreadable_token_is_an_error_never_not_configured_17981(redis):
    from autobot_shared.field_encryption import FieldDecryptionError

    redis.data[tbs.TELEGRAM_BOT_TOKEN_KEY] = "enc:fe1.AAAA"
    with pytest.raises(FieldDecryptionError):
        await tbs.get_telegram_bot_token()


@pytest.mark.asyncio
async def test_no_connection_says_nothing_about_the_token_23989(monkeypatch, caplog):
    client = MagicMock()
    client.tracked_request.side_effect = ConnectionError("no route to https://api.telegram.org/bothunter2/getMe")
    monkeypatch.setattr(tbs, "get_http_client", lambda: client)

    with pytest.raises(tbs.TelegramRequestFailed) as raised:
        await tbs.TelegramBotService(bot_token="hunter2").get_me()

    assert raised.value.__cause__ is None and raised.value.__suppress_context__, "the cause quotes the address"
    assert "ConnectionError" in caplog.text and "hunter2" not in caplog.text + str(raised.value)


def _telegram_answers(monkeypatch, body):
    """Telegram answers every request with HTTP 200 and *body*."""
    response = MagicMock(status=200, json=AsyncMock(return_value=body), text=AsyncMock(return_value=str(body)))
    answered = MagicMock(__aenter__=AsyncMock(return_value=response), __aexit__=AsyncMock(return_value=False))
    client = MagicMock(tracked_request=MagicMock(return_value=answered))
    monkeypatch.setattr(tbs, "get_http_client", lambda: client)
    return tbs.TelegramBotService(bot_token="hunter2")


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [401, 404])
async def test_a_token_refused_in_the_body_is_a_wrong_token_24100(monkeypatch, code):
    assert await _telegram_answers(monkeypatch, {"ok": False, "error_code": code}).get_me() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"ok": False, "error_code": 429, "description": "Too Many Requests"}, 429),
        ({"ok": False}, 200),
        ({"ok": True}, None),
        ({"ok": True, "result": {}}, None),
        ({"ok": True, "result": {"username": "a_bot"}}, None),
        (["ok"], None),
    ],
)
async def test_an_answer_that_names_no_bot_says_nothing_about_the_token_24100(monkeypatch, body, status):
    with pytest.raises(tbs.TelegramRequestFailed) as raised:
        await _telegram_answers(monkeypatch, body).get_me()
    assert raised.value.status == status


@pytest.mark.asyncio
async def test_a_webhook_refused_in_the_body_was_not_set_24100(monkeypatch, caplog):
    refusal = {"ok": False, "error_code": 400, "description": "bad webhook for sent-secret"}
    service = _telegram_answers(monkeypatch, refusal)

    with pytest.raises(tbs.TelegramRequestFailed) as raised:
        await service.set_webhook("https://hook.example.com/x", "sent-secret")

    assert raised.value.status == 400
    assert "bad webhook" in caplog.text and "sent-secret" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("body", "status"), [({"ok": False}, 200), ({}, None), ({"result": True}, None)])
async def test_only_a_plain_no_is_a_refusal_of_the_webhook_24100(monkeypatch, body, status):
    with pytest.raises(tbs.TelegramRequestFailed) as raised:
        await _telegram_answers(monkeypatch, body).set_webhook("https://hook.example.com/x", "sent-secret")
    assert raised.value.status == status
