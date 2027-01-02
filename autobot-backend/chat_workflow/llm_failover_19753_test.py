# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat path's failover seam (#19753): where text is emitted and tools run decides whether it may fire.

Drives the real ``_collect_llm_iteration_response`` -> ``_process_single_llm_iteration`` ->
``_stream_llm_response`` chain against a fake provider connection. Only the HTTP connection, the
provider registry and the degradation store are doubles; the coordinator is the real one.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from async_chat_workflow import WorkflowMessage
from chat_workflow.llm_failover import REFUSED_TEXT, IterationCall, _unanswered_items
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.models import LLMIterationContext
from llm_shared.fallback_chain import FallbackChain, FallbackChainManager
from llm_shared.models import LLMResponse
from llm_shared.provider_error_category import ProviderErrorCategory, ProviderFailure
from testkit.fake_http_client import FakeHttpClient, FakeReply, FakeStreamBody, ollama_chunk

COORDINATOR = "llm_shared.model_fallback_coordinator"
SEAM = "chat_workflow.llm_failover"


class _Store:
    def __init__(self, degraded=()):
        self.marks: list[tuple] = []
        self.degraded = set(degraded)

    async def mark_degraded(self, provider, model=None, **kwargs):
        self.marks.append((provider, model, kwargs))

    async def is_degraded(self, provider, model=None):
        return (provider, model) in self.degraded


def _registry(answer="backup answer", model="backup-model"):
    asked: list[str] = []

    async def dispatch(request):
        asked.append(request.model_name)
        return LLMResponse(content=answer, model=model, provider="ollama")

    registry = MagicMock()
    registry.get_provider_for_request = AsyncMock(
        return_value=MagicMock(provider_name="ollama", chat_completion=dispatch)
    )
    registry.asked = asked
    return registry


def _chains(provider="ollama", *, operator=False):
    mgr = FallbackChainManager.__new__(FallbackChainManager)
    chain = FallbackChain("primary-model", ["backup-model"], "ollama", [provider], operator_configured=operator)
    mgr._chains = {"primary-model": chain}
    return mgr


def _ctx(**kwargs):
    base = dict(
        ollama_endpoint="http://provider/api/generate",
        selected_model="primary-model",
        session_id="s1",
        terminal_session_id="t1",
        used_knowledge=False,
        rag_citations=[],
        workflow_messages=[],
        system_prompt="be brief",
        initial_prompt="hello",
    )
    base.update(kwargs)
    return LLMIterationContext(**base)


@contextmanager
def _world(registry, *, store=None, mgr=None):
    store = store or _Store()
    with (
        patch(f"{SEAM}.get_provider_registry", return_value=registry),
        patch(f"{SEAM}.get_degradation_store", return_value=store),
        patch(f"{COORDINATOR}.get_degradation_store", return_value=store),
        patch(f"{COORDINATOR}.get_fallback_chain_manager", return_value=mgr or _chains()),
        patch(f"{COORDINATOR}.emit_fallback_event", new=AsyncMock()) as emitted,
        patch(f"{COORDINATOR}.exhausted_window", new=AsyncMock(return_value=None)),
    ):
        yield SimpleNamespace(store=store, emitted=emitted)


async def _run(http, ctx, iteration=1, *, hand_picked=False):
    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    session = SimpleNamespace(metadata={"model_override": "primary-model"} if hand_picked else {})
    manager.get_or_create_session = AsyncMock(return_value=session)
    return [item async for item in manager._collect_llm_iteration_response(http, "hello", iteration, ctx)]


def _texts(items):
    return [i.content for i in items if isinstance(i, WorkflowMessage)]


# --------------------------------------------------------------------------------------------------
# A 503 from the primary, then a completed answer from the backup
# --------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_503_from_the_primary_is_followed_by_a_completed_answer_from_the_backup():
    http, registry = FakeHttpClient(FakeReply(503)), _registry()
    with _world(registry) as world:
        items = await _run(http, _ctx())

    assert items[-1] == ("backup answer", [])
    assert _texts(items) == ["backup answer"]
    assert items[0].metadata["failover"]["from_model"] == "primary-model"
    assert registry.asked == ["backup-model"]
    assert http.decrements == 1  # the primary connection was released
    assert world.store.marks == []  # one local request's 500 is not a reason to degrade the model for everyone
    assert world.emitted.await_args.kwargs["reason"] == "provider_unavailable"


@pytest.mark.asyncio
async def test_the_backup_gets_the_same_prompt_the_primary_got():
    registry, seen = _registry(), []
    provider = registry.get_provider_for_request.return_value
    inner = provider.chat_completion

    async def spy(request):
        seen.append(request.messages)
        return await inner(request)

    provider.chat_completion = spy
    with _world(registry):
        await _run(FakeHttpClient(FakeReply(503)), _ctx())
    assert seen == [[{"role": "system", "content": "be brief"}, {"role": "user", "content": "hello"}]]


@pytest.mark.asyncio
async def test_the_backup_keeps_the_reply_cap_the_budget_reserved():
    """#23416: the hop's max_tokens is the budget's num_predict, a real cap, so it is marked explicit and sent on."""
    registry, seen = _registry(), []
    provider = registry.get_provider_for_request.return_value
    inner = provider.chat_completion

    async def spy(request):
        seen.append((request.max_tokens, request.max_tokens_explicit))
        return await inner(request)

    provider.chat_completion = spy
    with _world(registry):
        await _run(FakeHttpClient(FakeReply(503)), _ctx())
    assert len(seen) == 1 and seen[0][0] is not None and seen[0][1] is True


@pytest.mark.asyncio
async def test_a_connection_failure_before_any_output_fails_over():
    http, registry = FakeHttpClient(error=aiohttp.ClientConnectionError("refused")), _registry()
    with _world(registry) as world:
        items = await _run(http, _ctx())
    assert items[-1] == ("backup answer", [])
    assert world.store.marks == [("ollama", "primary-model", {})]  # an unreachable server is down for everyone


@pytest.mark.asyncio
async def test_a_timeout_before_any_output_fails_over():
    http, registry = FakeHttpClient(error=asyncio.TimeoutError()), _registry()
    with _world(registry) as world:
        items = await _run(http, _ctx())
    assert items[-1] == ("backup answer", [])
    assert world.emitted.await_args.kwargs["reason"] == "timeout"


@pytest.mark.asyncio
async def test_a_healthy_primary_never_touches_the_backup():
    http = FakeHttpClient(FakeReply(200, FakeStreamBody([ollama_chunk("hi "), ollama_chunk("there", done=True)])))
    registry = _registry()
    with _world(registry):
        items = await _run(http, _ctx())
    assert items[-1][0] == "hi there"
    assert registry.asked == []


# --------------------------------------------------------------------------------------------------
# The not-acted guard: text emitted or a tool run means the error is surfaced
# --------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_turn_that_already_ran_a_tool_does_not_fail_over():
    http, registry = FakeHttpClient(FakeReply(503)), _registry()
    ctx = _ctx(execution_history=[{"tool": "run_shell", "status": "success"}])
    with _world(registry) as world:
        items = await _run(http, ctx, iteration=2)

    assert _texts(items) == ["LLM service error: 503"]
    assert items[-1] == (None, None)
    assert registry.asked == []
    assert world.store.marks == []


@pytest.mark.asyncio
async def test_a_tool_history_alone_blocks_failover_even_on_the_first_iteration():
    http, registry = FakeHttpClient(FakeReply(503)), _registry()
    with _world(registry):
        items = await _run(http, _ctx(execution_history=[{"tool": "x"}]), iteration=1)
    assert _texts(items) == ["LLM service error: 503"]
    assert registry.asked == []


@pytest.mark.asyncio
async def test_a_later_iteration_does_not_fail_over():
    http, registry = FakeHttpClient(FakeReply(503)), _registry()
    with _world(registry):
        items = await _run(http, _ctx(), iteration=2)
    assert _texts(items) == ["LLM service error: 503"]
    assert registry.asked == []


@pytest.mark.asyncio
async def test_a_message_already_shown_this_turn_blocks_failover():
    http, registry = FakeHttpClient(FakeReply(503)), _registry()
    shown = WorkflowMessage(type="thought", content="thinking", metadata={})
    with _world(registry):
        items = await _run(http, _ctx(workflow_messages=[shown]))
    assert _texts(items) == ["LLM service error: 503"]
    assert registry.asked == []


@pytest.mark.asyncio
async def test_a_failure_after_text_was_streamed_is_surfaced_not_replayed():
    body = FakeStreamBody([ollama_chunk("partial ")], then_raise=aiohttp.ClientPayloadError("cut off"))
    http, registry = FakeHttpClient(FakeReply(200, body)), _registry()
    got = []
    with _world(registry), pytest.raises(aiohttp.ClientPayloadError):
        manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
        manager.get_or_create_session = AsyncMock(return_value=SimpleNamespace(metadata={}))
        async for item in manager._collect_llm_iteration_response(http, "hello", 1, _ctx()):
            got.append(item)
    assert any(isinstance(i, WorkflowMessage) and "partial" in i.content for i in got)  # the text was shown
    assert registry.asked == []  # and no second answer was fetched on top of it


@pytest.mark.asyncio
async def test_an_error_nobody_can_fix_by_switching_model_is_surfaced():
    http, registry = FakeHttpClient(FakeReply(400)), _registry()
    with _world(registry):
        items = await _run(http, _ctx())
    assert _texts(items) == [REFUSED_TEXT]
    assert registry.asked == []


#: What a turn that has not acted shows for each kind of failure. A new category must be given a line here.
_UNANSWERED = {
    ProviderErrorCategory.NETWORK: "lookup",
    ProviderErrorCategory.TIMEOUT: "lookup",
    ProviderErrorCategory.PROVIDER_UNAVAILABLE: "lookup",
    ProviderErrorCategory.AUTHENTICATION: "lookup",
    ProviderErrorCategory.RATE_LIMIT: "lookup",
    ProviderErrorCategory.BILLING: "lookup",
    ProviderErrorCategory.PERMANENT: "refused",
    ProviderErrorCategory.UNKNOWN: "original",
}


def test_every_failure_category_is_classified():
    assert set(_UNANSWERED) == set(ProviderErrorCategory)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("category", "status", "shown"),
    [pytest.param(category, None, shown, id=category.value) for category, shown in _UNANSWERED.items()]
    + [
        pytest.param(ProviderErrorCategory.PERMANENT, 404, "lookup", id="model-not-found"),
        pytest.param(ProviderErrorCategory.PERMANENT, 413, "refused", id="too-large"),
    ],
)
async def test_only_a_model_out_of_reach_gets_the_knowledge_lookup(category, status, shown):
    call = IterationCall(manager=None, ctx=_ctx(), iteration=1, prompt="hello")
    failure = ProviderFailure(category, "raw provider words", status=status)

    with patch(f"{SEAM}.lookup_items", AsyncMock(return_value=["the lookup"])) as lookup:
        items = await _unanswered_items(call, failure)

    if shown == "lookup":
        assert items == ["the lookup"]
        return
    lookup.assert_not_awaited()
    if shown == "original":
        assert items is None
        return
    message, end = items
    assert (message.type, message.content, end) == ("error", REFUSED_TEXT, (None, None))
    assert "raw provider words" not in str(message.metadata)


@pytest.mark.asyncio
async def test_a_failover_that_itself_fails_surfaces_the_original_error():
    http, registry = FakeHttpClient(FakeReply(503)), _registry()
    registry.get_provider_for_request = AsyncMock(side_effect=RuntimeError("registry down"))
    with _world(registry):
        items = await _run(http, _ctx())
    assert _texts(items) == ["LLM service error: 503"]


# --------------------------------------------------------------------------------------------------
# Skip window, return to primary, hand-picked model
# --------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_primary_inside_its_skip_window_is_not_called_at_all():
    http, registry = FakeHttpClient(FakeReply(200, FakeStreamBody([ollama_chunk("x", done=True)]))), _registry()
    with _world(registry, store=_Store(degraded={("ollama", "primary-model")})) as world:
        items = await _run(http, _ctx())
    assert http.posts == []
    assert items[-1] == ("backup answer", [])
    assert world.store.marks == []  # already held: not re-marked, so the window does not stretch


@pytest.mark.asyncio
async def test_the_primary_is_used_again_once_its_hold_ends():
    http, registry = (
        FakeHttpClient(FakeReply(200, FakeStreamBody([ollama_chunk("primary again", done=True)]))),
        _registry(),
    )
    with _world(registry, store=_Store()):  # nothing degraded: the mark expired
        items = await _run(http, _ctx())
    assert items[-1][0] == "primary again"
    assert len(http.posts) == 1
    assert registry.asked == []


@pytest.mark.asyncio
async def test_a_hand_picked_model_is_still_tried_even_inside_its_skip_window():
    http, registry = FakeHttpClient(FakeReply(200, FakeStreamBody([ollama_chunk("mine", done=True)]))), _registry()
    with _world(registry, store=_Store(degraded={("ollama", "primary-model")})):
        items = await _run(http, _ctx(), hand_picked=True)
    assert items[-1][0] == "mine"
    assert registry.asked == []


@pytest.mark.asyncio
async def test_a_primary_held_out_does_not_skip_once_the_turn_has_acted():
    http = FakeHttpClient(FakeReply(200, FakeStreamBody([ollama_chunk("still primary", done=True)])))
    registry = _registry()
    with _world(registry, store=_Store(degraded={("ollama", "primary-model")})):
        items = await _run(http, _ctx(execution_history=[{"tool": "x"}]), iteration=2)
    assert items[-1][0] == "still primary"
    assert registry.asked == []


# --------------------------------------------------------------------------------------------------
# Data locality: a local model's prompt does not reach an external provider unless the operator said so
# --------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_local_primary_never_fails_over_to_an_external_provider_on_a_default_chain():
    http, registry = FakeHttpClient(FakeReply(503)), _registry()
    with _world(registry, mgr=_chains(provider="openai", operator=False)):
        items = await _run(http, _ctx())
    assert _texts(items) == ["LLM service error: 503"]
    assert registry.asked == []  # nothing was sent anywhere


@pytest.mark.asyncio
async def test_a_local_primary_fails_over_to_an_external_provider_on_an_operator_chain():
    http, registry = FakeHttpClient(FakeReply(503)), _registry()
    with _world(registry, mgr=_chains(provider="openai", operator=True)):
        items = await _run(http, _ctx())
    assert items[-1] == ("backup answer", [])


# --------------------------------------------------------------------------------------------------
# Hand-picked model; image; what the backup request carries; one user's failure and another's route
# --------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_hand_picked_model_never_fails_over_silently_and_is_not_marked():
    http, registry = FakeHttpClient(FakeReply(503)), _registry()
    with _world(registry) as world:
        items = await _run(http, _ctx(), hand_picked=True)
    assert _texts(items) == ["LLM service error: 503"]
    assert items[-1] == (None, None)
    assert registry.asked == []
    assert world.store.marks == []
    assert world.emitted.await_count == 0


@pytest.mark.asyncio
async def test_a_hand_picked_model_whose_connection_fails_raises_as_before():
    http, registry = FakeHttpClient(error=aiohttp.ClientConnectionError("refused")), _registry()
    with _world(registry) as world, pytest.raises(aiohttp.ClientConnectionError):
        await _run(http, _ctx(), hand_picked=True)
    assert registry.asked == []
    assert world.store.marks == []


@pytest.mark.asyncio
async def test_a_turn_carrying_a_screenshot_surfaces_because_a_screenshot_means_a_tool_ran():
    from chat_workflow.manager import _extract_latest_tool_screenshot

    history = [{"tool": "browser", "status": "success", "base64_image": "AAAA"}]
    assert _extract_latest_tool_screenshot(history) == "AAAA"
    assert _extract_latest_tool_screenshot([]) is None  # no tool, no image: it cannot exist on a fresh turn

    http, registry = FakeHttpClient(FakeReply(503)), _registry()
    with _world(registry):
        items = await _run(http, _ctx(execution_history=history))
    assert _texts(items) == ["LLM service error: 503"]
    assert registry.asked == []


@pytest.mark.asyncio
async def test_the_backup_request_carries_the_primarys_temperature_and_top_p_and_nothing_provider_specific():
    seen = []
    registry = _registry()
    provider = registry.get_provider_for_request.return_value
    inner = provider.chat_completion

    async def spy(request):
        seen.append(request)
        return await inner(request)

    provider.chat_completion = spy
    # Values that differ from LLMRequest's own defaults, so "carried" cannot be confused with "defaulted".
    options = {"temperature": 0.123, "top_p": 0.456, "num_ctx": 99999}
    payload = patch.object(ChatWorkflowManager, "_get_llm_request_payload", return_value={"options": options})
    with _world(registry), payload:
        await _run(FakeHttpClient(FakeReply(503)), _ctx())
    (request,) = seen
    assert (request.temperature, request.top_p) == (0.123, 0.456)
    assert request.stream is False and not request.tools and request.json_schema is None
    assert 99999 not in (request.max_tokens, *request.metadata.values())  # num_ctx is an Ollama option: not carried


@pytest.mark.asyncio
async def test_one_users_local_failure_leaves_the_next_users_route_unchanged():
    registry = _registry()
    with _world(registry) as world:
        await _run(
            FakeHttpClient(FakeReply(503)), _ctx(session_id="user-a")
        )  # user A's request fails and is answered by the backup
        healthy = FakeHttpClient(FakeReply(200, FakeStreamBody([ollama_chunk("b's answer", done=True)])))
        items = await _run(healthy, _ctx(session_id="user-b"))
    assert world.store.marks == []
    assert len(healthy.posts) == 1  # user B still goes to the primary
    assert items[-1][0] == "b's answer"


@pytest.mark.asyncio
async def test_a_callers_rejected_credential_surfaces_on_the_chat_path():
    from llm_shared.run_credentials import llm_principal_scope

    http, registry = FakeHttpClient(FakeReply(401)), _registry()
    with _world(registry) as world, llm_principal_scope("u1", "o1"):
        items = await _run(http, _ctx())
    assert _texts(items) == ["LLM service error: 401"]
    assert registry.asked == [] and world.store.marks == []


def test_an_informational_notice_is_not_turn_activity_but_model_output_is():
    from chat_workflow.attachment_context import NOTICE_TYPE
    from chat_workflow.llm_failover import turn_has_acted

    notice, text = SimpleNamespace(type=NOTICE_TYPE), SimpleNamespace(type="response")
    assert not turn_has_acted(SimpleNamespace(execution_history=[], workflow_messages=[notice]), 1)
    assert turn_has_acted(SimpleNamespace(execution_history=[], workflow_messages=[notice, text]), 1)


def test_the_backup_request_carries_the_reply_cap_as_max_tokens_and_no_thinking_kwargs():
    """#21864 sizes the hop check with the cap; #20922: api_kwargs (thinking) are documented as not carried."""
    from chat_workflow.llm_failover import IterationCall, _build_request

    class _Mgr:
        def _get_llm_request_payload(self, model, prompt, system):
            return {"options": {"temperature": 0.7, "top_p": 0.9, "num_predict": 2048}, "think": True}

    ctx = SimpleNamespace(selected_model="m", system_prompt="sys", session_id="s")
    request = _build_request(IterationCall(manager=_Mgr(), ctx=ctx, iteration=1, prompt="hi"))
    assert request.max_tokens == 2048
    assert "think" not in request.metadata and "api_kwargs" not in request.metadata
