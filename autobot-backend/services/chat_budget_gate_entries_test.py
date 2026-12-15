# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat budget gate at the entries that found it missing in review (#16845).

Compare, the REST send path, the two transcript streams, graph resume, and the
hourly window (#20586). See ``chat_budget_gate_test.py`` for the gate itself.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import fakeredis.aioredis as fakeredis_async
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient

import services.budget_policy as bp_mod
import services.chat_budget_bounds as guard
import services.chat_budget_gate as gate
from autobot_shared.time_utils import now_utc
from llm_shared.models import LLMRequest, LLMResponse
from llm_shared.run_credentials import get_llm_principal, llm_principal_scope
from services.budget_policy import (
    ACTION_ALERT_THEN_PAUSE,
    ACTION_PAUSE,
    PERIOD_DAY,
    PERIOD_HOUR,
    SCOPE_TENANT,
    SCOPE_USER,
    BudgetPolicy,
    create_policy,
)
from services.llm_cost_tracker import LLMCostTracker

USER, ORG = "alice", "acme"


@pytest_asyncio.fixture
async def redis(monkeypatch):
    client = fakeredis_async.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)

    async def _client(*_a, **_k):
        return client

    monkeypatch.setattr(bp_mod, "get_async_redis_client", _client)
    monkeypatch.setattr(gate, "get_async_redis_client", _client)
    monkeypatch.setattr(guard, "SPEND_CACHE_TTL_SECONDS", 0)
    guard.reset_state()
    monkeypatch.setattr("services.audit.audit.record", AsyncMock())
    yield client
    await client.aclose()


async def _over_budget(redis, user=USER, period=PERIOD_DAY, limit=1.0):
    await create_policy(
        BudgetPolicy(
            scope=SCOPE_USER, scope_id=user, period=period, threshold_usd=limit, action=ACTION_ALERT_THEN_PAUSE
        )
    )
    key = f"{gate.USER_SPEND_NS}:{user}:daily:{now_utc().strftime('%Y-%m-%d')}"
    await redis.incrbyfloat(key, limit * 3)


async def _spend_this_hour(redis, namespace, subject, usd):
    await redis.incrbyfloat(bp_mod.hourly_spend_key(namespace, subject), usd)


@pytest.mark.asyncio
async def test_hourly_policy_refuses_at_its_limit_from_the_hourly_counter(redis):
    await _over_budget(redis, period=PERIOD_HOUR)  # a big DAY total, and nothing in the hour
    with llm_principal_scope(USER, ORG):
        await gate.enforce_chat_budget()  # the day total is not the hour's spend
        await _spend_this_hour(redis, gate.USER_SPEND_NS, USER, 1.0)
        with pytest.raises(gate.ChatBudgetExceeded) as refused:
            await gate.enforce_chat_budget()
    assert refused.value.policy.period == PERIOD_HOUR


@pytest.mark.asyncio
async def test_hourly_tenant_policy_refuses_at_its_limit(redis):
    await create_policy(
        BudgetPolicy(scope=SCOPE_TENANT, scope_id=ORG, period=PERIOD_HOUR, threshold_usd=2.0, action=ACTION_PAUSE)
    )
    with llm_principal_scope("bob", ORG):
        await _spend_this_hour(redis, gate.TENANT_SPEND_NS, ORG, 1.99)
        await gate.enforce_chat_budget()
        await _spend_this_hour(redis, gate.TENANT_SPEND_NS, ORG, 0.02)
        with pytest.raises(gate.ChatBudgetExceeded):
            await gate.enforce_chat_budget()


@pytest.mark.asyncio
async def test_recorded_spend_lands_in_the_hourly_counters_of_user_agent_and_tenant(redis):
    record = SimpleNamespace(cost_usd=1.5, user_id=USER, agent_id="agent-1")
    with llm_principal_scope(USER, ORG):
        await gate.record_hourly_spend(record)
    for namespace, subject in (
        (gate.USER_SPEND_NS, USER),
        (gate.LLMCostTracker.AGENT_TOTALS_KEY, "agent-1"),
        (gate.TENANT_SPEND_NS, ORG),
    ):
        key = bp_mod.hourly_spend_key(namespace, subject)
        assert float(await redis.get(key)) == 1.5
        assert 0 < await redis.ttl(key) <= bp_mod.HOURLY_COUNTER_TTL
        assert await bp_mod.get_namespace_period_spend(namespace, subject, PERIOD_HOUR) == 1.5


@pytest.mark.asyncio
async def test_one_event_lands_in_one_hour_for_every_scope_across_an_hour_boundary(redis, monkeypatch):
    """One timestamp for all scopes: a key builder sampling its own clock would split the event across hours."""
    start = datetime(2026, 1, 1, 10, 59, 59, tzinfo=timezone.utc)
    later = iter(start + timedelta(hours=n) for n in range(1, 10))
    monkeypatch.setattr(gate, "now_utc", lambda: start)
    monkeypatch.setattr(bp_mod, "now_utc", lambda: next(later))
    with llm_principal_scope(USER, ORG):
        await gate.record_hourly_spend(SimpleNamespace(cost_usd=1.5, user_id=USER, agent_id="agent-1"))
    stamps = {key.rsplit(":", 1)[-1] for key in await redis.keys(f"{bp_mod._HOURLY_NS}:*")}
    assert stamps == {start.strftime(bp_mod._HOURLY_STAMP)}


@pytest.mark.asyncio
async def test_daily_policy_ignores_the_hourly_counter(redis):
    await create_policy(
        BudgetPolicy(scope=SCOPE_USER, scope_id=USER, period=PERIOD_DAY, threshold_usd=1.0, action=ACTION_PAUSE)
    )
    await _spend_this_hour(redis, gate.USER_SPEND_NS, USER, 5.0)
    with llm_principal_scope(USER, ORG):
        await gate.enforce_chat_budget()


def test_compare_refuses_with_402_before_the_stream_starts(redis, monkeypatch):
    from api import chat_compare
    from auth_middleware import get_current_user

    app = FastAPI()
    app.include_router(chat_compare.router)
    app.dependency_overrides[get_current_user] = lambda: {"id": USER, "org_id": ORG}
    monkeypatch.setattr(chat_compare, "_get_compare_interface", AsyncMock())
    fan_out = MagicMock()
    monkeypatch.setattr(chat_compare, "_fan_out_stream", fan_out)
    import asyncio

    asyncio.run(_over_budget(redis))
    response = TestClient(app).post("/chat/compare", json={"prompt": "hi", "models": ["a/b"]})
    assert response.status_code == 402
    assert response.json()["detail"]["i18n_key"] == "chat.errors.budgetExhausted"
    fan_out.assert_not_called()


@pytest.mark.asyncio
async def test_rest_send_shows_the_refusal_not_a_generic_retry(redis):
    from api.chat import _generate_ai_response

    request = LLMRequest(messages=[{"role": "user", "content": "hi"}])
    with llm_principal_scope(USER, ORG):
        await _over_budget(redis)
        refusal = await gate.chat_budget_refusal(request)
    service = MagicMock(chat=AsyncMock(return_value=refusal))
    reply, raw = await _generate_ai_response(service, [], "s", "r")
    assert raw is None
    assert reply["role"] == "assistant" and reply["content"] == refusal.error
    assert reply["metadata"]["error_code"] == gate.CHAT_BUDGET_ERROR_CODE
    assert reply["metadata"]["i18n_key"] == gate.CHAT_BUDGET_I18N_KEY

    other = MagicMock(chat=AsyncMock(return_value=LLMResponse(content="", error="Please try again. quota")))
    reply, _ = await _generate_ai_response(other, [], "s", "r")
    assert "try again" in reply["content"] and "metadata" not in reply


@pytest.mark.asyncio
async def test_a_text_that_looks_like_a_refusal_is_not_one():
    from services.chat_budget_gate import is_budget_refusal

    assert not is_budget_refusal(LLMResponse(content="", error=gate.ChatBudgetExceeded.__name__))


@pytest.mark.asyncio
async def test_transcript_stream_sends_the_refusal_message(monkeypatch):
    from api import transcripts

    policy = BudgetPolicy(scope=SCOPE_USER, scope_id=USER, period=PERIOD_DAY, threshold_usd=2.0)
    exc = gate.ChatBudgetExceeded(policy, 3.0)

    async def _stream(*_a, **_k):
        raise exc
        yield  # pragma: no cover

    monkeypatch.setattr(transcripts, "get_llm_service", lambda: SimpleNamespace(stream=_stream))
    monkeypatch.setattr(transcripts, "_analysis_messages", lambda *_: [])
    chunks = [c async for c in transcripts._stream_analysis("t", MagicMock(), user_id=USER)]
    assert exc.message in "".join(chunks) and "Analysis failed" not in "".join(chunks)


@pytest.mark.asyncio
async def test_transcript_websocket_runs_under_the_canonical_principal(monkeypatch):
    from api import transcripts

    seen = {}

    async def _stream(_content, _request, *, user_id, recording_id):
        seen["principal"], seen["spend_id"] = get_llm_principal(), user_id
        yield "x"

    ws = MagicMock(receive_json=AsyncMock(return_value={}), send_text=AsyncMock(), close=AsyncMock())
    ws.client_state = transcripts.WebSocketState.CONNECTED
    monkeypatch.setattr(transcripts, "TranscriptAnalyzeRequest", lambda **_: MagicMock())
    monkeypatch.setattr(transcripts, "_validate_analysis_request", lambda _r: None)
    monkeypatch.setattr(transcripts, "_load_transcript_content", AsyncMock(return_value="c"))
    monkeypatch.setattr(transcripts, "_stream_analysis", _stream)
    # ``id`` differs from ``user_id``: the transcriber id is user_id, the principal id (chat's key) is id.
    user = {"id": "principal-1", "user_id": "legacy-1", "org_id": ORG}
    await transcripts._run_analysis_session(ws, "7", user)
    assert seen["principal"] == ("principal-1", ORG)
    assert seen["spend_id"] == "principal-1"


@pytest.mark.asyncio
async def test_transcriber_ask_sends_the_refusal_as_an_error_event(monkeypatch):
    from transcriber.routes import ai

    policy = BudgetPolicy(scope=SCOPE_USER, scope_id=USER, period=PERIOD_DAY, threshold_usd=2.0)
    exc = gate.ChatBudgetExceeded(policy, 3.0)

    async def _stream(*_a, **_k):
        assert get_llm_principal() == ("principal-1", ORG)
        raise exc
        yield  # pragma: no cover

    monkeypatch.setattr(ai, "get_llm_service", lambda: SimpleNamespace(stream=_stream))
    monkeypatch.setattr(ai, "build_segment_list", AsyncMock(return_value=[]))
    monkeypatch.setattr(ai, "caller_can_access", lambda *_: True)
    monkeypatch.setattr(ai, "get_system_prompt", lambda *_a, **_k: "s")
    monkeypatch.setattr(ai, "build_context", lambda _s: "c")
    db = MagicMock(get_recording=AsyncMock(return_value=object()))
    request = SimpleNamespace(
        state=SimpleNamespace(user=SimpleNamespace(id="legacy-1", principal_id="principal-1", org_id=ORG))
    )
    response = await ai.ai_ask(3, SimpleNamespace(action="summary", custom_question=None), request, db)
    body = "".join([c async for c in response.body_iterator])
    assert exc.message in body and "AI analysis failed" not in body


@pytest.mark.asyncio
async def test_resumed_graph_turn_runs_under_the_principal(monkeypatch):
    import chat_workflow.attachment_context as attachment_mod
    import chat_workflow.graph as graph_mod
    from chat_workflow import manager as manager_mod

    seen = {}

    async def _turn(*_a, **_k):
        seen["principal"] = get_llm_principal()
        yield "msg"

    monkeypatch.setattr(graph_mod, "get_compiled_graph", AsyncMock(return_value=object()))
    monkeypatch.setattr(manager_mod, "stream_graph_turn", _turn)
    monkeypatch.setattr(attachment_mod, "resume_command", AsyncMock(return_value=object()))
    out = [
        m
        async for m in manager_mod.ChatWorkflowManager.resume_graph(
            MagicMock(), "s", {"approved": True}, auth_scope={"user_id": USER, "org_id": ORG}
        )
    ]
    assert out == ["msg"] and seen["principal"] == (USER, ORG)
    assert get_llm_principal() is None


def test_anthropic_gateway_refuses_with_402(redis, monkeypatch):
    import asyncio

    from api import anthropic_compat

    app = FastAPI()
    app.include_router(anthropic_compat.router)
    monkeypatch.setattr(anthropic_compat, "_resolve_auth", AsyncMock(return_value=({"id": USER, "org_id": ORG}, None)))
    monkeypatch.setattr(anthropic_compat._oai_limiter, "check_or_429", AsyncMock())
    monkeypatch.setattr(
        anthropic_compat, "get_provider_registry", MagicMock(side_effect=AssertionError("provider reached"))
    )
    asyncio.run(_over_budget(redis))
    body = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
    response = TestClient(app).post("/messages", json=body)
    assert response.status_code == 402
    assert response.json()["detail"]["i18n_param_keys"]["scope"] == "chat.errors.budgetScope.user"


@pytest.mark.asyncio
async def test_hourly_counters_stay_out_of_the_agent_and_user_cost_listings(redis):
    """The listings SCAN ``llm_cost:by_agent:*`` / ``by_user:*`` and hgetall each hit; a string counter there
    raised WRONGTYPE and emptied both listings (#20586)."""
    tracker = LLMCostTracker()
    for namespace, subject in ((tracker.AGENT_TOTALS_KEY, "agent-1"), (tracker.USER_TOTALS_KEY, USER)):
        totals = {"cost_usd": "2.5", "input_tokens": 10, "output_tokens": 20, "call_count": 1}
        await redis.hset(f"{namespace}:{subject}", mapping=totals)
    with llm_principal_scope(USER, ORG):
        await gate.record_hourly_spend(SimpleNamespace(cost_usd=1.5, user_id=USER, agent_id="agent-1"))
    assert await redis.exists(bp_mod.hourly_spend_key(gate.USER_SPEND_NS, USER))  # the counters exist
    tracker.get_redis = AsyncMock(return_value=redis)
    agents, users = await tracker.get_all_agent_costs(), await tracker.get_all_user_costs()
    assert [(a["agent_id"], a["cost_usd"]) for a in agents] == [("agent-1", 2.5)]
    assert [(u["user_id"], u["cost_usd"]) for u in users] == [(USER, 2.5)]


def _tracker(redis) -> LLMCostTracker:
    tracker = LLMCostTracker()
    tracker.get_redis = AsyncMock(return_value=redis)
    tracker._redis_pricing_lookup = AsyncMock(return_value=None)
    tracker.calculate_cost = MagicMock(return_value=2.5)  # pricing is not what these tests are about
    return tracker


@pytest.mark.asyncio
async def test_a_tracked_call_is_in_the_hour_before_the_evaluation_is_dispatched(redis, monkeypatch):
    """The evaluator reads the counters; dispatching it before the write left the crossing unseen (#20586)."""
    order = []
    write = gate.record_hourly_spend

    async def _write(record):
        order.append("hourly")
        await write(record)

    monkeypatch.setattr(gate, "record_hourly_spend", _write)
    monkeypatch.setattr("services.budget_policy.trigger_budget_evaluation", lambda **_k: order.append("evaluate"))
    with llm_principal_scope(USER, ORG):
        record = await _tracker(redis).track_usage(
            provider="p", model="m", input_tokens=1_000_000, output_tokens=0, user_id=USER, agent_id="agent-1"
        )
    assert record.cost_usd > 0 and order == ["hourly", "evaluate"]
    for namespace, subject in ((gate.USER_SPEND_NS, USER), (gate.TENANT_SPEND_NS, ORG)):
        assert float(await redis.get(bp_mod.hourly_spend_key(namespace, subject))) == record.cost_usd


async def _post_usage(redis, monkeypatch, user, **body_fields):
    from api import usage
    from api.schemas_analytics import UsageRecordEndpointRequest

    monkeypatch.setattr(usage, "get_cost_tracker", lambda: _tracker(redis))
    monkeypatch.setattr(usage, "named_user_principal", AsyncMock(side_effect=lambda uid: (uid, "")))  # no user table
    body = UsageRecordEndpointRequest(provider="p", model="m", input_tokens=1_000_000, output_tokens=0, **body_fields)
    return await usage.record_usage_event(body, current_user=user)


CALLER = {"user_id": USER, "username": USER, "org_id": ORG, "role": "user"}


@pytest.mark.asyncio
async def test_the_usage_route_counts_the_hour_once_and_for_the_callers_organisation(redis, monkeypatch):
    result = await _post_usage(redis, monkeypatch, CALLER)
    assert result["cost_usd"] > 0
    for namespace, subject in ((gate.USER_SPEND_NS, USER), (gate.TENANT_SPEND_NS, ORG)):
        assert float(await redis.get(bp_mod.hourly_spend_key(namespace, subject))) == result["cost_usd"]
    daily = f"{gate.TENANT_SPEND_NS}:{ORG}:daily:{now_utc().strftime('%Y-%m-%d')}"
    assert float(await redis.get(daily)) == result["cost_usd"]  # the daily organisation total agrees with the hour


@pytest.mark.asyncio
async def test_a_non_admin_cannot_record_usage_against_another_user(redis, monkeypatch):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as refused:
        await _post_usage(redis, monkeypatch, CALLER, user_id="victim")
    assert refused.value.status_code == 403
    assert await redis.get(bp_mod.hourly_spend_key(gate.USER_SPEND_NS, "victim")) is None


@pytest.mark.asyncio
async def test_an_admin_may_record_usage_against_another_user(redis, monkeypatch):
    result = await _post_usage(redis, monkeypatch, {**CALLER, "role": "admin"}, user_id="bob")
    assert float(await redis.get(bp_mod.hourly_spend_key(gate.USER_SPEND_NS, "bob"))) == result["cost_usd"]


@pytest.mark.asyncio
async def test_the_usage_route_bills_the_principal_id_the_budget_gate_reads(redis, monkeypatch):
    """A caller whose username is not their principal id: the gate keys a user's budget by the id."""
    caller = {"user_id": "uuid-A", "username": "alice", "org_id": ORG, "role": "user"}
    await create_policy(
        BudgetPolicy(scope=SCOPE_USER, scope_id="uuid-A", period=PERIOD_HOUR, threshold_usd=1.0, action=ACTION_PAUSE)
    )
    with llm_principal_scope("uuid-A", ORG):
        await gate.enforce_chat_budget()  # nothing spent yet
    result = await _post_usage(redis, monkeypatch, caller)
    assert await redis.get(bp_mod.hourly_spend_key(gate.USER_SPEND_NS, "alice")) is None
    assert await guard.cached_spend(gate.USER_SPEND_NS, "uuid-A", PERIOD_HOUR) == result["cost_usd"]
    with llm_principal_scope("uuid-A", ORG), pytest.raises(gate.ChatBudgetExceeded):
        await gate.enforce_chat_budget()


@pytest.mark.asyncio
async def test_a_caller_may_name_their_own_principal_id_but_not_their_username(redis, monkeypatch):
    """The username counts as self only without a principal id: it could be another user's id."""
    from fastapi import HTTPException

    caller = {"user_id": "uuid-A", "username": "alice", "org_id": ORG, "role": "user"}
    await _post_usage(redis, monkeypatch, caller, user_id="uuid-A")
    with pytest.raises(HTTPException) as refused:
        await _post_usage(redis, monkeypatch, caller, user_id="alice")
    assert refused.value.status_code == 403
    await _post_usage(redis, monkeypatch, {"username": "alice", "role": "user"}, user_id="alice")  # no principal id


async def _usage_me(redis, monkeypatch, user, recent):
    from api import usage

    tracker = _tracker(redis)
    tracker.get_recent_usage = AsyncMock(return_value=recent)
    monkeypatch.setattr(usage, "get_cost_tracker", lambda: tracker)
    return await usage.get_my_usage(current_user=user)


async def _totals(redis, uid, cost, calls):
    await redis.hset(
        f"{LLMCostTracker.USER_TOTALS_KEY}:{uid}",
        mapping={"cost_usd": cost, "input_tokens": 10, "output_tokens": 20, "call_count": calls},
    )


@pytest.mark.asyncio
async def test_my_usage_of_a_caller_with_an_id_reads_only_that_id(redis, monkeypatch):
    """A username can equal another principal's id, so it is not read; those records stay for admins."""
    caller = {"user_id": "uuid-A", "username": "alice", "org_id": ORG, "role": "user"}
    await _totals(redis, "alice", 1.5, 1)
    await _totals(redis, "uuid-A", 2.0, 2)
    recent = [{"user_id": "alice", "id": "r1"}, {"user_id": "uuid-A", "id": "r2"}, {"user_id": "bob", "id": "r3"}]
    result = await _usage_me(redis, monkeypatch, caller, recent)
    assert (result["cost_usd"], result["call_count"], result["input_tokens"]) == (2.0, 2, 10)
    assert [r["id"] for r in result["recent_requests"]] == ["r2"]


@pytest.mark.asyncio
async def test_my_usage_of_a_caller_with_no_id_reads_the_username_key(redis, monkeypatch):
    await _totals(redis, "dev_admin", 1.5, 1)
    result = await _usage_me(redis, monkeypatch, {"username": "dev_admin", "role": "admin"}, [])
    assert (result["cost_usd"], result["call_count"]) == (1.5, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("victim", ["run:victim", "victim-id", "11111111-2222-3333-4444-555555555555"])
async def test_a_username_equal_to_a_victims_id_can_neither_bill_nor_read_the_victim(redis, monkeypatch, victim):
    from fastapi import HTTPException

    attacker = {"user_id": "uuid-X", "username": victim, "org_id": ORG, "role": "user"}
    with pytest.raises(HTTPException) as refused:
        await _post_usage(redis, monkeypatch, attacker, user_id=victim)
    assert refused.value.status_code == 403
    await _totals(redis, victim, 9.0, 9)
    result = await _usage_me(redis, monkeypatch, attacker, [{"user_id": victim, "id": "r1"}])
    assert result.get("found") is not True and result["recent_requests"] == []


@pytest.mark.asyncio
async def test_my_usage_with_username_equal_to_id_is_one_read(redis, monkeypatch):
    await _totals(redis, USER, 1.5, 1)
    result = await _usage_me(redis, monkeypatch, {"user_id": USER, "username": USER, "role": "user"}, [])
    assert (result["cost_usd"], result["call_count"]) == (1.5, 1)
