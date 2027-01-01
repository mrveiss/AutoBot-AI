# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The trigger service reads the async client, so the event loop is never held (#24525)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.trigger_service import TriggerDefinition, TriggerService, TriggerType
from services.trigger_service_test import _fake_async_redis_store, _make_config


class TestRedisCallsAreAwaited:
    """The service reads the async client, so the event loop is never held (#24525)."""

    @pytest.mark.asyncio
    async def test_list_reads_all_triggers_with_one_mget(self) -> None:
        redis = _fake_async_redis_store()
        svc = TriggerService()
        with patch("services.trigger_service.get_async_redis_client", return_value=redis):
            await svc.register_trigger(_make_config(TriggerType.CRON))
            await svc.register_trigger(_make_config(TriggerType.CRON))
            redis.get.reset_mock()
            assert len(await svc.list_triggers()) == 2

        redis.mget.assert_awaited_once()
        redis.get.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_two_firings_at_once_are_both_counted(self) -> None:
        redis = _fake_async_redis_store()
        svc = TriggerService()
        with patch("services.trigger_service.get_async_redis_client", return_value=redis):
            trigger_id = await svc.register_trigger(_make_config(TriggerType.CRON))
            await asyncio.gather(svc._update_fire_metadata(trigger_id), svc._update_fire_metadata(trigger_id))
            stored = await svc._load_trigger(trigger_id)

        assert stored.fire_count == 2

    @pytest.mark.asyncio
    async def test_a_published_message_fires_through_the_async_pubsub(self, monkeypatch) -> None:
        async def _listen():
            yield {"type": "subscribe", "data": 1}
            yield {"type": "message", "data": '{"n": 1}'}

        pubsub = MagicMock(subscribe=AsyncMock(), listen=_listen)
        tdef = TriggerDefinition("t1", TriggerType.REDIS_PUBSUB, "wf", {"channel": "c"}, [], True, "2026-01-01")
        svc = TriggerService()
        monkeypatch.setattr(svc, "_load_trigger", AsyncMock(return_value=tdef))
        fire = AsyncMock()
        monkeypatch.setattr(svc, "fire_trigger", fire)

        assert await svc._fire_for_messages(tdef, pubsub, {"channel": "c"}) is True
        fire.assert_awaited_once_with("t1", {"n": 1, "channel": "c"})
