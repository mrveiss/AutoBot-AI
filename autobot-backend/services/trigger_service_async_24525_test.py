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
    async def test_idle_timeouts_are_not_errors_and_a_message_fires(self, monkeypatch) -> None:
        message = {"type": "message", "data": '{"n": 1}'}
        pubsub = MagicMock(get_message=AsyncMock(side_effect=[None, message, None, message]))
        tdef = TriggerDefinition("t1", TriggerType.REDIS_PUBSUB, "wf", {"channel": "c"}, [], True, "2026-01-01")
        svc = TriggerService()
        monkeypatch.setattr(svc, "_load_trigger", AsyncMock(side_effect=[tdef, None]))
        fire = AsyncMock()
        monkeypatch.setattr(svc, "fire_trigger", fire)

        await svc._fire_for_messages(tdef, pubsub, {"channel": "c"})

        fire.assert_awaited_once_with("t1", {"n": 1, "channel": "c"})
        assert all(call.kwargs["timeout"] > 0 for call in pubsub.get_message.await_args_list)
