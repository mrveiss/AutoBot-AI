# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for LLC notification router (GH#8255)."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

import fakeredis.aioredis
import pytest

from llc.notifications import router as router_module
from llc.notifications.publisher import LLCWebSocketPublisher
from llc.notifications.router import LLCNotificationRouter


@pytest.fixture(autouse=True)
def _lock_redis(monkeypatch):  # noqa: ANN001, ANN201
    """start() takes the single-instance lock (#21456): give it a Redis of its own instead of the real one."""
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(router_module, "get_async_redis_client", AsyncMock(return_value=client))


class _FakePublisher:
    def __init__(self):
        self.calls: list[dict] = []

    async def publish(self, company_id, event_type, entity_type, entity_id, payload, actor_id=None):
        self.calls.append(
            dict(
                company_id=company_id,
                event_type=event_type,
                entity_type=entity_type,
                entity_id=entity_id,
                payload=payload,
                actor_id=actor_id,
            )
        )


@pytest.mark.asyncio
async def test_dispatch_routes_to_publisher():
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)

    msg = {
        "type": "pmessage",
        "channel": b"llc:budget:warning",
        "data": json.dumps(
            {
                "event_type": "budget_warning_80",
                "company_id": "company-abc",
                "entity_type": "budget",
                "entity_id": "budget-1",
                "payload": {"threshold": 80},
            }
        ).encode(),
    }
    await router._dispatch(msg)

    assert len(pub.calls) == 1
    assert pub.calls[0]["company_id"] == "company-abc"
    assert pub.calls[0]["event_type"] == "budget_warning_80"
    assert pub.calls[0]["payload"] == {"threshold": 80}


@pytest.mark.asyncio
async def test_dispatch_skips_missing_company_id():
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)

    msg = {
        "type": "pmessage",
        "channel": b"llc:agent:paused",
        "data": json.dumps({"event_type": "agent_paused", "entity_type": "agent", "entity_id": "a1"}).encode(),
    }
    await router._dispatch(msg)
    assert pub.calls == []


@pytest.mark.asyncio
async def test_dispatch_ignores_non_message_types():
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)

    msg = {"type": "subscribe", "channel": b"llc:budget:*", "data": 1}
    await router._dispatch(msg)
    assert pub.calls == []


@pytest.mark.asyncio
async def test_dispatch_handles_invalid_json():
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)

    msg = {"type": "pmessage", "channel": b"llc:budget:*", "data": b"not-json"}
    await router._dispatch(msg)
    assert pub.calls == []


@pytest.mark.asyncio
async def test_start_stop_lifecycle():
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)

    async def _fake_subscribe_loop():
        await asyncio.sleep(10)

    with patch.object(router, "_subscribe_loop", side_effect=_fake_subscribe_loop):
        await router.start()
        assert router._task and not router._task.done()
        await router.stop()
        assert router._task.done()


@pytest.mark.asyncio
async def test_start_is_idempotent():
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)

    async def _sleep():
        await asyncio.sleep(10)

    with patch.object(router, "_subscribe_loop", side_effect=_sleep):
        await router.start()
        task_before = router._task
        await router.start()
        assert router._task is task_before
        await router.stop()


@pytest.mark.asyncio
async def test_reconnects_on_redis_failure():
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)
    call_count = 0

    async def _flaky_subscribe():
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise ConnectionError("redis down")
        router._stop_event.set()

    with patch.object(router, "_subscribe_loop", side_effect=_flaky_subscribe):
        with patch("llc.notifications.router._RECONNECT_DELAY", 0):
            await router.start()
            await asyncio.wait_for(router._task, timeout=2)
            await router.stop()

    assert call_count == 3


@pytest.mark.asyncio
async def test_publisher_pushes_to_live_event_manager():
    pub = LLCWebSocketPublisher()
    mock_lem = AsyncMock()

    import llc.notifications.publisher as pub_mod

    orig_lem = pub_mod.get_live_event_manager
    pub_mod.get_live_event_manager = lambda: mock_lem  # type: ignore[assignment]
    try:
        await pub.publish(
            company_id="c1",
            event_type="agent_paused",
            entity_type="agent",
            entity_id="a1",
            payload={"reason": "budget"},
        )
    finally:
        pub_mod.get_live_event_manager = orig_lem  # type: ignore[assignment]

    mock_lem.publish.assert_awaited_once()
    call_args = mock_lem.publish.call_args
    assert call_args[0][0] == "company:c1"
    assert call_args[0][1] == "agent_paused"
    envelope = call_args[0][2]
    assert envelope["company_id"] == "c1"
    assert envelope["entity_id"] == "a1"
    # #21338: the frontend reads the producer's fields at payload.payload (useLlcCompanyNotices.ts).
    assert envelope["payload"] == {"reason": "budget"}
    assert "reason" not in envelope


@pytest.mark.asyncio
async def test_publisher_survives_live_event_manager_failure():
    pub = LLCWebSocketPublisher()
    mock_lem = AsyncMock()
    mock_lem.publish.side_effect = RuntimeError("lem down")

    import llc.notifications.publisher as pub_mod

    orig_lem = pub_mod.get_live_event_manager
    pub_mod.get_live_event_manager = lambda: mock_lem  # type: ignore[assignment]
    try:
        await pub.publish(
            company_id="c1",
            event_type="budget_exhausted",
            entity_type="budget",
            entity_id="b1",
            payload={},
        )
    finally:
        pub_mod.get_live_event_manager = orig_lem  # type: ignore[assignment]

    mock_lem.publish.assert_awaited_once()


class _FakeWS:
    def __init__(self) -> None:
        from starlette.websockets import WebSocketState

        self.client_state = WebSocketState.CONNECTED
        self.messages: list[dict] = []

    async def send_json(self, message: dict) -> None:
        self.messages.append(message)


class _CountingStream:
    def __init__(self) -> None:
        self._n = 0

    async def next_event_id(self, channel: str) -> int:
        self._n += 1
        return self._n

    async def append(self, channel: str, message: dict) -> None:
        return None


@pytest.mark.asyncio
async def test_router_event_reaches_only_its_company_22564(monkeypatch):
    """#22564: company A's router event is not delivered to a client of company B.

    Also pins that nothing reaches the global EventManager broadcast or its persistence hook.
    """
    import event_manager as em_mod
    import live_event_manager as lem_mod
    import llc.notifications.publisher as pub_mod

    monkeypatch.setattr(lem_mod, "get_channel_event_stream", lambda: _CountingStream())
    live = lem_mod.LiveEventManager()
    # The real singleton: catches a global publish whatever the import style.
    events = em_mod.get_event_manager()
    previous_hook = events._persistence_hook
    broadcast, persisted = AsyncMock(), AsyncMock()
    events.register_websocket_broadcast(broadcast)
    events.register_persistence_hook(persisted)
    monkeypatch.setattr(pub_mod, "get_live_event_manager", lambda: live)
    try:
        await _publish_and_assert_scoped(live, broadcast, persisted)
    finally:
        events.unregister_websocket_broadcast(broadcast)
        events.register_persistence_hook(previous_hook)


async def _publish_and_assert_scoped(live, broadcast, persisted) -> None:
    """Publish for company A; only A's client gets it and the global manager sees nothing."""
    ws_a, ws_b = _FakeWS(), _FakeWS()
    await live.subscribe(ws_a, "company:A")
    await live.subscribe(ws_b, "company:B")

    await LLCWebSocketPublisher().publish("A", "agent_paused", "agent", "a1", {"reason": "budget"})
    await live.drain()

    assert [m["event_type"] for m in ws_a.messages] == ["agent_paused"]
    assert ws_b.messages == []
    broadcast.assert_not_awaited()
    persisted.assert_not_awaited()


@pytest.mark.asyncio
async def test_integration_publish_then_dispatch():
    """Publish event through router dispatch and verify publisher receives it."""
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)

    event_data = {
        "event_type": "approval_created",
        "company_id": "co-xyz",
        "entity_type": "approval",
        "entity_id": "appr-1",
        "payload": {"title": "Hire engineer"},
        "actor_id": "agent-ceo",
    }
    msg = {
        "type": "pmessage",
        "channel": b"llc:approval:created",
        "data": json.dumps(event_data).encode(),
    }
    await router._dispatch(msg)

    assert pub.calls[0]["company_id"] == "co-xyz"
    assert pub.calls[0]["actor_id"] == "agent-ceo"
    assert pub.calls[0]["payload"] == {"title": "Hire engineer"}


_CO_A = "11111111-1111-4111-8111-111111111111"
_CO_B = "22222222-2222-4222-8222-222222222222"


def _producer_msg(channel: str, body: dict) -> dict:
    return {"type": "pmessage", "channel": channel.encode(), "data": json.dumps(body).encode()}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event_type",
    [
        "budget.soft_alert",
        "budget.hard_stop",
        "budget.company_soft_alert",
        "budget.company_hard_stop",
        "work_item.handoff_ready",
        "work_item.handoff",
    ],
)
async def test_notifications_channel_republished_with_channel_company(event_type):
    """Producer events on llc:notifications:{id} reach company:{id} (#21080)."""
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)

    await router._dispatch(_producer_msg(f"llc:notifications:{_CO_A}", {"event_type": event_type, "agent_id": "a1"}))

    assert len(pub.calls) == 1
    assert pub.calls[0]["company_id"] == _CO_A
    assert pub.calls[0]["event_type"] == event_type
    assert pub.calls[0]["payload"] == {"agent_id": "a1"}


def test_router_subscribes_to_notifications_channel():
    from llc.notifications.router import _PATTERNS

    assert "llc:notifications:*" in _PATTERNS


@pytest.mark.asyncio
async def test_underivable_company_is_dropped_and_logged(caplog):
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)

    with caplog.at_level("WARNING"):
        await router._dispatch(_producer_msg("llc:budget:warning", {"event_type": "budget.soft_alert"}))
        await router._dispatch(_producer_msg("llc:notifications:", {"event_type": "budget.soft_alert"}))

    assert pub.calls == []
    assert caplog.text.count("no company_id derivable") == 2


@pytest.mark.asyncio
async def test_payload_company_ignored_on_notifications_channel():
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)
    await router._dispatch(_producer_msg(f"llc:notifications:{_CO_A}", {"event_type": "x", "company_id": _CO_B}))
    assert [c["company_id"] for c in pub.calls] == [_CO_A]


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "a:b", "co-7", f"{_CO_A}:{_CO_B}"])
async def test_invalid_notifications_channel_dropped_never_payload_fallback(suffix, caplog):
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)
    with caplog.at_level("WARNING"):
        await router._dispatch(_producer_msg(f"llc:notifications:{suffix}", {"event_type": "x", "company_id": _CO_B}))
    assert pub.calls == []
    assert "no company_id derivable" in caplog.text


@pytest.mark.asyncio
async def test_non_dict_payload_drops_flat_company_id():
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)
    await router._dispatch(
        _producer_msg(f"llc:notifications:{_CO_A}", {"event_type": "x", "payload": "s", "company_id": _CO_B, "k": 1})
    )
    assert pub.calls[0]["payload"] == {"k": 1}


_COMPANY_COUNTS = {"spent_cents": 9000, "budget_cents": 10000, "ts": "2026-11-21T10:00:00+00:00"}


def _watchdog_company_body(event_type: str) -> dict:
    """The body BudgetWatchdog._notify publishes for a company-level notice (budget_watchdog.py:203/:214)."""
    body = {"event_type": event_type, "company_id": _CO_A, **_COMPANY_COUNTS}
    if event_type == "budget.company_soft_alert":
        body["ratio"] = 0.9
    return body


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", ["budget.company_soft_alert", "budget.company_hard_stop"])
async def test_company_notice_real_watchdog_shape(event_type):
    """The watchdog's real company-level body: channel company wins, company_id never lands in the payload."""
    pub = _FakePublisher()
    router = LLCNotificationRouter(publisher=pub)
    body = _watchdog_company_body(event_type)

    await router._dispatch(_producer_msg(f"llc:notifications:{_CO_A}", body))

    expected = {k: v for k, v in body.items() if k not in ("event_type", "company_id")}
    assert len(pub.calls) == 1
    assert pub.calls[0]["company_id"] == _CO_A
    assert pub.calls[0]["event_type"] == event_type
    assert pub.calls[0]["payload"] == expected
