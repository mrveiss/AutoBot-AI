# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Wiring tests for the Telegram bot channel route (Issue #9006).

These verify the inbound path is actually reachable and dispatched:
- the router is registered exactly once (core registry; NOT duplicated in the
  integration registry, which would double-mount the routes),
- the webhook/config routes are exposed,
- the gateway TelegramAdapter normalizes a raw Telegram Update into a
  GatewayMessage (text, command, and file attachments),
- command handling produces the expected replies.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis.aioredis
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api import telegram_bot, telegram_bot_save
from autobot_shared import leader_lease
from initialization.router_registry.integration_routers import INTEGRATION_ROUTER_CONFIGS
from services import telegram_bot_service as tbs


class TestRouterRegistration:
    """The Telegram webhook router must be registered exactly once to be reachable."""

    def test_telegram_router_in_core_registry(self):
        from initialization.router_registry.core_routers import load_core_routers

        names = [name for (_router, _prefix, _tags, name) in load_core_routers()]
        assert "telegram_bot" in names

    def test_telegram_not_duplicated_in_integration_registry(self):
        # Telegram is mounted via core_routers; a second entry here would
        # double-mount /telegram/* routes and OpenAPI operations (GH#9006).
        module_paths = [cfg[0] for cfg in INTEGRATION_ROUTER_CONFIGS]
        assert "api.telegram_bot" not in module_paths

    def test_telegram_router_exposes_routes(self):
        assert hasattr(telegram_bot, "router")
        paths = {route.path for route in telegram_bot.router.routes}
        assert "/telegram/webhook" in paths
        assert "/telegram/config" in paths


class TestGatewayNormalization:
    """A raw Telegram Update normalizes through the gateway TelegramAdapter."""

    def _gateway(self):
        from services.gateway.gateway_manager import GatewayManager

        return GatewayManager()

    @pytest.mark.asyncio
    async def test_text_message_normalizes(self):
        raw = {
            "platform": "telegram",
            "message": {
                "message_id": 11,
                "date": 1700000000,
                "chat": {"id": 4242, "type": "private"},
                "from": {"id": 99},
                "text": "hi bot",
            },
        }
        unified = await self._gateway().normalize_message(raw)
        assert unified.platform == "telegram"
        assert unified.user_id == "99"
        assert unified.channel_id == "4242"
        assert unified.message == "hi bot"
        assert unified.metadata.get("is_command") is not True

    @pytest.mark.asyncio
    async def test_command_message_normalizes(self):
        raw = {
            "platform": "telegram",
            "message": {
                "message_id": 12,
                "date": 1700000001,
                "chat": {"id": 4242, "type": "private"},
                "from": {"id": 99},
                "text": "/status now",
            },
        }
        unified = await self._gateway().normalize_message(raw)
        assert unified.metadata.get("is_command") is True
        assert unified.metadata.get("command") == "status"
        assert unified.metadata.get("command_args") == ["now"]

    @pytest.mark.asyncio
    async def test_document_attachment_normalizes(self):
        raw = {
            "platform": "telegram",
            "message": {
                "message_id": 13,
                "date": 1700000002,
                "chat": {"id": 4242, "type": "private"},
                "from": {"id": 99},
                "document": {"file_id": "doc-1", "file_name": "x.pdf", "mime_type": "application/pdf"},
            },
        }
        unified = await self._gateway().normalize_message(raw)
        assert unified.metadata.get("has_file") is True
        assert unified.metadata.get("file_id") == "doc-1"
        assert unified.metadata.get("file_type") == "document"


class TestCommandHandling:
    """Basic command handling (/help, /status) returns user-facing replies (GH#9006 AC)."""

    @pytest.mark.asyncio
    async def test_status_command(self):
        from api.telegram_bot import _handle_command

        reply = await _handle_command("status", [], chat_id="4242", message_id=1)
        assert reply is not None and "online" in reply.lower()

    @pytest.mark.asyncio
    async def test_help_command_lists_commands(self):
        from api.telegram_bot import _handle_command

        reply = await _handle_command("help", [], chat_id="4242", message_id=1)
        assert reply is not None
        assert "/status" in reply and "/help" in reply

    @pytest.mark.asyncio
    async def test_unknown_command_returns_none(self):
        from api.telegram_bot import _handle_command

        reply = await _handle_command("nope", [], chat_id="4242", message_id=1)
        assert reply is None


class TestCaptionlessMediaRouting:
    """Caption-less media must not crash ChatMessage construction (GH#10483)."""

    @pytest.mark.asyncio
    async def test_captionless_attachment_gets_placeholder_content(self, monkeypatch):
        from api import telegram_bot as tg
        from services.gateway.gateway_manager import GatewayManager

        captured: dict = {}

        async def fake_process(message, **kwargs):
            captured["message"] = message
            return SimpleNamespace(content="ack")

        async def fake_send(*args, **kwargs):
            captured["sent"] = True

        # Lazily-imported deps are patched at their source modules.
        monkeypatch.setattr("api.chat.process_chat_message", fake_process)
        monkeypatch.setattr(tg, "send_telegram_response", fake_send)
        monkeypatch.setattr(tg, "chat_history_manager_for", lambda state: object())
        monkeypatch.setattr("utils.lazy_singleton.lazy_init_singleton", lambda state, name, cls: object())

        # A document with no caption normalizes to an empty message + has_file.
        unified = await GatewayManager().normalize_message(
            {
                "platform": "telegram",
                "message": {
                    "message_id": 21,
                    "date": 1700000003,
                    "chat": {"id": 4242, "type": "private"},
                    "from": {"id": 99},
                    "document": {"file_id": "doc-9", "file_name": "x.pdf", "mime_type": "application/pdf"},
                },
            }
        )
        assert unified.message == ""
        assert unified.metadata.get("has_file") is True

        app = SimpleNamespace(state=SimpleNamespace())
        # Without the fix this raises pydantic ValidationError (content min_length=1).
        await tg._route_to_chat_and_reply(app, unified)

        assert captured["message"].content == "[document attachment]"
        assert captured.get("sent") is True


class _NotJson(Exception):
    """As the HTTP client's error for an answer that is no JSON: it has the HTTP status of the answer."""

    status = 200


class TestConfigurationIsAllOrNothing:
    """#24100: Telegram agrees first, then all settings are stored in one step."""

    BEFORE = {tbs.TELEGRAM_BOT_TOKEN_KEY: "sealed-before", tbs.TELEGRAM_INGEST_MODE_KEY: "polling"}
    HOOK = "https://hook.example.com/api/telegram/webhook"

    @pytest.fixture
    def telegram(self, monkeypatch):
        """Telegram accepts everything; ``calls`` is what it was asked and what was stored, in order."""
        calls: list = []
        stored = dict(self.BEFORE)

        def _asked(name, answer=None):
            async def _call(*_args):
                calls.append(name)
                return answer

            return AsyncMock(side_effect=_call)

        async def _mset(values):
            calls.append("stored")
            stored.update(values)

        service = SimpleNamespace(get_me=_asked("getMe", {"id": 42}), set_webhook=_asked("setWebhook"))
        redis = SimpleNamespace(mset=AsyncMock(side_effect=_mset))
        monkeypatch.setattr(telegram_bot, "TelegramBotService", lambda **_kwargs: service)
        monkeypatch.setattr(telegram_bot, "delete_webhook", _asked("deleteWebhook"))
        monkeypatch.setattr(tbs, "get_redis_client", AsyncMock(return_value=redis))
        monkeypatch.setattr(tbs, "seal_tagged", lambda value, context: f"sealed {value}")
        self._lease_store(monkeypatch, fakeredis.aioredis.FakeRedis(decode_responses=True))
        return SimpleNamespace(service=service, redis=redis, stored=stored, calls=calls)

    @staticmethod
    def _lease_store(monkeypatch, answer) -> None:
        monkeypatch.setattr(leader_lease, "get_async_redis_client", AsyncMock(return_value=answer))

    async def _configure(self, **settings):
        return await telegram_bot.configure_telegram_bot(telegram_bot.TelegramBotConfigRequest(**settings))

    async def _refused(self, **settings) -> HTTPException:
        with pytest.raises(HTTPException) as refused:
            await self._configure(bot_token="new", **settings)
        return refused.value

    @pytest.mark.asyncio
    async def test_a_webhook_is_set_and_then_everything_is_stored(self, telegram):
        answer = await self._configure(bot_token="new", webhook_url=self.HOOK)

        url, secret = telegram.service.set_webhook.await_args.args
        assert telegram.calls == ["getMe", "setWebhook", "stored"]
        assert url == answer.webhook_url == self.HOOK and answer.ingest_mode == "webhook"
        assert telegram.stored == {
            tbs.TELEGRAM_BOT_TOKEN_KEY: "sealed new",
            tbs.TELEGRAM_BOT_ID_KEY: "42",
            tbs.TELEGRAM_INGEST_MODE_KEY: "webhook",
            tbs.TELEGRAM_WEBHOOK_SECRET_KEY: f"sealed {secret}",
        }

    @pytest.mark.asyncio
    async def test_selecting_polling_deletes_the_webhook(self, telegram):
        answer = await self._configure(bot_token="new", ingest_mode="polling")

        assert telegram.calls == ["getMe", "deleteWebhook", "stored"]
        assert answer.webhook_url is None and telegram.stored[tbs.TELEGRAM_INGEST_MODE_KEY] == "polling"
        assert tbs.TELEGRAM_WEBHOOK_SECRET_KEY not in telegram.stored

    @pytest.mark.parametrize("before", ["polling", "webhook"])
    @pytest.mark.parametrize("address", [None, "", "  "])
    def test_webhook_mode_without_an_address_is_refused_and_changes_nothing(self, telegram, before, address):
        """#24134: Telegram got no address and the poller stopped, so the bot received nothing."""
        telegram.stored[tbs.TELEGRAM_INGEST_MODE_KEY] = before
        kept = dict(telegram.stored)
        app = FastAPI()
        app.include_router(telegram_bot.router)
        app.dependency_overrides[telegram_bot.check_admin_permission] = lambda: True

        # The token may be another bot's: the rule asks for the address whatever was set before.
        body = {"bot_token": "new", "ingest_mode": "webhook", "webhook_url": address}
        answer = TestClient(app).post("/telegram/config", json=body)

        assert answer.status_code == 422 and "webhook_url is required" in answer.text
        assert telegram.calls == [] and telegram.stored == kept

    @pytest.mark.asyncio
    async def test_no_verdict_on_the_token_is_a_503_and_stores_nothing(self, telegram):
        """#23989: an outage says nothing about the token, so it is not reported as a wrong one."""
        telegram.service.get_me.side_effect = telegram_bot.TelegramRequestFailed(503)
        answer = await self._refused(webhook_url=self.HOOK)

        assert answer.status_code == 503 and "could not check" in answer.detail
        assert telegram.stored == self.BEFORE and telegram.calls == []

    @pytest.mark.asyncio
    async def test_a_wrong_token_is_called_invalid(self, telegram):
        telegram.service.get_me = AsyncMock(return_value=None)
        answer = await self._refused(webhook_url=self.HOOK)

        assert answer.status_code == 400 and "Invalid" in answer.detail
        assert telegram.stored == self.BEFORE and telegram.calls == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("failure", "code", "detail"),
        [
            (telegram_bot.TelegramRequestFailed(400), 400, telegram_bot_save.REFUSED),
            (telegram_bot.TelegramRequestFailed(429), 503, telegram_bot_save.REFUSED),
            (telegram_bot.TelegramRequestFailed(502), 503, telegram_bot_save.NO_ANSWER),
            (telegram_bot.TelegramRequestFailed(), 503, telegram_bot_save.NO_ANSWER),
            (TimeoutError(), 503, telegram_bot_save.NO_ANSWER),
            (_NotJson("https://api.telegram.org/botnew/setWebhook"), 503, telegram_bot_save.NO_ANSWER),
        ],
    )
    @pytest.mark.parametrize("mode", ["webhook", "polling"])
    async def test_a_change_telegram_did_not_make_stores_nothing(self, telegram, mode, failure, code, detail):
        step = telegram.service.set_webhook if mode == "webhook" else telegram_bot.delete_webhook
        step.side_effect = failure
        answer = await self._refused(ingest_mode=mode, webhook_url=self.HOOK if mode == "webhook" else None)

        assert (answer.status_code, answer.detail) == (code, detail)
        assert answer.__cause__ is None and answer.__suppress_context__, "the cause can quote the address"
        assert telegram.stored == self.BEFORE

    @pytest.mark.asyncio
    async def test_settings_that_cannot_be_stored_are_reported_as_such(self, telegram):
        telegram.redis.mset.side_effect = ConnectionError("down")
        answer = await self._refused(webhook_url=self.HOOK)

        assert (answer.status_code, answer.detail) == (500, telegram_bot_save.NOT_STORED)
        assert telegram.stored == self.BEFORE

    @pytest.mark.asyncio
    async def test_settings_whose_storing_is_not_confirmed_are_not_called_unsaved(self, telegram):
        """The store can have saved them before its answer was lost."""

        async def _saved_but_no_answer(values):
            telegram.stored.update(values)
            raise ConnectionError("lost")

        telegram.redis.mset.side_effect = _saved_but_no_answer
        answer = await self._refused(webhook_url=self.HOOK)

        assert telegram.stored != self.BEFORE
        assert "not known whether" in answer.detail and "save again" in answer.detail

    @pytest.mark.asyncio
    async def test_settings_that_cannot_be_encrypted_leave_telegram_as_it_is(self, telegram, monkeypatch):
        monkeypatch.setattr(tbs, "seal_tagged", MagicMock(side_effect=ValueError("no key")))
        answer = await self._refused(webhook_url=self.HOOK)

        assert (answer.status_code, answer.detail) == (500, telegram_bot_save.NOT_ENCRYPTED)
        assert telegram.calls == ["getMe"]
        assert telegram.stored == self.BEFORE

    @pytest.mark.asyncio
    async def test_of_two_saves_at_the_same_moment_one_is_made_whole(self, telegram):
        """#24141: Telegram could keep the secret of the one save, and the store that of the other."""
        answers: list = []
        both_answered = asyncio.Event()

        async def _wait_for_the_other(*_args):
            telegram.calls.append("setWebhook")
            await asyncio.wait_for(both_answered.wait(), timeout=5)

        async def _save(token: str):
            try:
                answers.append(await self._configure(bot_token=token, webhook_url=self.HOOK))
            except HTTPException as exc:
                answers.append((exc.status_code, exc.detail))
                both_answered.set()

        telegram.service.set_webhook.side_effect = _wait_for_the_other
        await asyncio.wait_for(asyncio.gather(_save("one"), _save("two")), timeout=10)

        assert answers[0] == (409, telegram_bot_save.SAVING) and answers[1].status == "success"
        assert telegram.calls == ["getMe", "setWebhook", "stored"], "the refused one asked and stored nothing"
        _url, secret = telegram.service.set_webhook.await_args.args
        assert telegram.stored[tbs.TELEGRAM_WEBHOOK_SECRET_KEY] == f"sealed {secret}"

    @pytest.mark.asyncio
    async def test_the_next_save_does_not_wait_for_the_one_before(self, telegram):
        telegram.service.set_webhook.side_effect = telegram_bot.TelegramRequestFailed(400)
        await self._refused(webhook_url=self.HOOK)
        assert (await self._configure(bot_token="new", ingest_mode="polling")).status == "success"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", ["no client", "an error"])
    async def test_without_the_store_telegram_is_not_asked(self, telegram, monkeypatch, how):
        client = AsyncMock(return_value=None) if how == "no client" else AsyncMock(side_effect=ConnectionError("down"))
        monkeypatch.setattr(leader_lease, "get_async_redis_client", client)
        answer = await self._refused(webhook_url=self.HOOK)

        assert (answer.status_code, answer.detail) == (503, telegram_bot_save.NO_STORE)
        assert telegram.calls == [] and telegram.stored == self.BEFORE

    @pytest.mark.asyncio
    async def test_a_save_that_lost_its_lease_says_that_the_outcome_is_not_known(self, telegram, monkeypatch):
        lost = AsyncMock(side_effect=leader_lease.LeaderLeaseLost("x"))
        monkeypatch.setattr(leader_lease.LeaderLease, "run_while_held", lost)
        answer = await self._refused(webhook_url=self.HOOK)
        assert (answer.status_code, answer.detail) == (503, telegram_bot_save.CUT_OFF)
