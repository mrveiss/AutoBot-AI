# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Vision support of a local model comes from the runtime's reported capabilities alone (#21770).

A screenshot of the chat loop goes to its model only when the provider layer's image rule lets it through; otherwise
nothing of it is sent and the person is told why, once per turn.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.ssot_constants import PATH_OLLAMA_GENERATE
from autobot_shared.ssot_hosted_models import hosted_default_model
from autobot_shared.url_safety import PRIVATE, PUBLIC
from chat_workflow import reasoning_kwargs
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.models import LLMIterationContext
from llm_shared import provider_egress
from llm_shared import vision_capability as vc
from testkit.fake_http_client import FakeHttpClient, FakeReply, FakeStreamBody, ollama_chunk

_ENDPOINT = f"http://ollama.test:11434{PATH_OLLAMA_GENERATE}"


@pytest.fixture(autouse=True)
def _clean_cache():
    vc.reset_vision_capability_cache()
    yield
    vc.reset_vision_capability_cache()


def _client(body=None, status=200, exc=None):
    resp = MagicMock(status=status)

    async def _json():
        return body

    resp.json = _json

    @asynccontextmanager
    async def _cm():
        yield resp

    calls = []

    async def _post(url, **kwargs):
        calls.append((url, kwargs))
        if exc:
            raise exc
        return _cm()

    client = MagicMock()
    client.post = _post
    client.calls = calls
    return client


async def _resolve(client, model):
    with patch.object(vc, "get_http_client", return_value=client):
        return await vc.resolve_model_supports_vision(model, _ENDPOINT)


async def test_reported_vision_wins_over_unmatched_name() -> None:
    client = _client({"capabilities": ["completion", "vision"]})
    assert await _resolve(client, "my-local-model:7b") is True
    assert client.calls[0][0] == "http://ollama.test:11434/api/show"
    assert client.calls[0][1]["json"] == {"model": "my-local-model:7b"}


async def test_reported_capabilities_without_vision_beat_matching_name() -> None:
    assert await _resolve(_client({"capabilities": ["completion"]}), "llava:13b") is False


@pytest.mark.parametrize(
    "client",
    [_client(status=500), _client(exc=OSError("down")), _client({"details": {}})],
)
async def test_a_failed_or_missing_answer_is_not_a_yes_whatever_the_name(client) -> None:
    assert await _resolve(client, "llava:13b") is False


async def test_the_runtime_is_asked_again_after_a_failed_lookup(monkeypatch) -> None:
    monkeypatch.setattr(vc, "VISION_CAPABILITY_FAILURE_TTL_S", 0.0)
    assert await _resolve(_client(status=500), "llava:13b") is False
    assert await _resolve(_client({"capabilities": ["vision"]}), "llava:13b") is True


async def test_second_turn_makes_no_second_request() -> None:
    client = _client({"capabilities": ["vision"]})
    await _resolve(client, "m")
    await _resolve(client, "m")
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "endpoint",
    ["http://ollama.test:11434", "http://ollama.test:11434/", _ENDPOINT],
)
async def test_show_url_has_the_path_exactly_once(endpoint) -> None:
    client = _client({"capabilities": ["vision"]})
    with patch.object(vc, "get_http_client", return_value=client):
        assert await vc.resolve_model_supports_vision("m", endpoint) is True
    assert client.calls[0][0] == "http://ollama.test:11434/api/show"


async def test_without_an_endpoint_there_is_no_request_and_no_yes() -> None:
    client = _client({"capabilities": ["vision"]})
    with patch.object(vc, "get_http_client", return_value=client):
        assert await vc.resolve_model_supports_vision("llava", "") is False
    assert client.calls == []


def test_payload_honours_resolved_capability_over_name() -> None:
    mgr = ChatWorkflowManager.__new__(ChatWorkflowManager)
    kwargs = {"image_b64": "aGVsbG8=", "ollama_endpoint": _ENDPOINT}
    with_cap = mgr._get_llm_request_payload("unmatched", "p", vision_capable=True, **kwargs)
    without = mgr._get_llm_request_payload("llava:13b", "p", vision_capable=False, **kwargs)
    assert with_cap["images"] == ["aGVsbG8="]
    assert "images" not in without


@pytest.mark.parametrize("provider", ["openai", "anthropic", "mistral", "vertexai", "openrouter", "bedrock"])
def test_a_hosted_default_model_that_reads_images_is_known_by_name(provider: str) -> None:
    """A hosted API reports no capabilities, so a default left out of the patterns would be refused every image."""
    assert vc.model_name_suggests_vision(hosted_default_model(provider))


@pytest.mark.parametrize("provider", ["groq", "huggingface"])
def test_a_hosted_default_model_that_takes_text_only_is_not(provider: str) -> None:
    assert not vc.model_name_suggests_vision(hosted_default_model(provider))


# --- a screenshot of the chat loop ---------------------------------------------------------------------------------

_SCREENSHOT = "aGVsbG8="


def _turn(**fields) -> LLMIterationContext:
    """A turn whose last two tool results carry a screenshot."""
    steps = [{"tool": "screenshot", "status": "success", "base64_image": image} for image in ("b2xk", _SCREENSHOT)]
    defaults = {
        "ollama_endpoint": _ENDPOINT,
        "selected_model": "seeing",
        "session_id": "s1",
        "terminal_session_id": "t1",
        "used_knowledge": False,
        "rag_citations": [],
        "workflow_messages": [],
        "execution_history": steps,
    }
    return LLMIterationContext(**{**defaults, **fields})


@pytest.fixture
def chat(monkeypatch):
    """Runs one pass of the chat loop: ``(the payload it posted, its notices)``; the stored notices are on it."""
    stored = AsyncMock()
    monkeypatch.setattr(reasoning_kwargs, "persist_notices", stored)
    monkeypatch.setattr(reasoning_kwargs, "resolve_model_supports_thinking", AsyncMock(return_value=False))
    monkeypatch.setattr("chat_workflow.manager.budget_refusal_message", AsyncMock(return_value=None))
    monkeypatch.setattr("chat_workflow.turn_control.ollama_turn_model", AsyncMock(return_value="seeing"))
    monkeypatch.setattr("chat_workflow.llm_failover.send_point_notices", AsyncMock(return_value=[]))

    async def _pass(ctx, *, locality=PRIVATE, resolves=True, selected="ollama", capabilities=("vision",)):
        vc.reset_vision_capability_cache()
        addresses = ["an address"] if resolves else []
        monkeypatch.setattr(provider_egress, "url_locality_async", AsyncMock(return_value=locality))
        monkeypatch.setattr(provider_egress, "resolve_url_addresses_async", AsyncMock(return_value=addresses))
        monkeypatch.setattr(provider_egress, "is_internal_origin", AsyncMock(return_value=False))
        monkeypatch.setattr(reasoning_kwargs, "chosen_llm_provider", lambda: selected)
        monkeypatch.setattr(vc, "get_http_client", lambda: _client({"capabilities": list(capabilities)}))
        manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
        http = FakeHttpClient(FakeReply(200, FakeStreamBody([ollama_chunk("a page", done=True)])))
        items = [item async for item in manager._collect_llm_iteration_response(http, "what is it?", 2, ctx)]
        assert items[-1][0] == "a page"
        return http.posts[0], [item for item in items if getattr(item, "type", "") == "attachment_notice"]

    _pass.stored = stored
    return _pass


@pytest.mark.parametrize(
    "case",
    [{}, {"selected": "anthropic"}, {"locality": PUBLIC}],
    ids=["local-and-selected", "local", "selected"],
)
async def test_the_chat_sends_a_screenshot_to_a_local_or_selected_model_that_reads_it(chat, case) -> None:
    payload, notices = await chat(_turn(), **case)
    assert payload["images"] == [_SCREENSHOT] and notices == []


@pytest.mark.parametrize(
    ("case", "code", "reason"),
    [
        ({"capabilities": ("completion",)}, "screenshot", "not known to read images"),
        ({"locality": PUBLIC, "selected": "anthropic"}, "screenshot", "not selected for images"),
        (
            {"locality": PUBLIC, "resolves": False, "selected": "anthropic"},
            "screenshot_unresolved",
            "could not be resolved",
        ),
    ],
    ids=["text-model", "neither-local-nor-selected", "address-not-resolved"],
)
async def test_a_screenshot_the_rule_keeps_back_is_not_sent_and_the_person_is_told_once(
    chat, case, code, reason
) -> None:
    ctx = _turn()

    payload, notices = await chat(ctx, **case)

    assert "images" not in payload and payload["prompt"] == "what is it?"
    assert [notice.metadata["code"] for notice in notices] == [code] and reason in notices[0].content
    chat.stored.assert_awaited_once_with("s1", notices)
    ctx.execution_history.append({"tool": "screenshot", "status": "success", "base64_image": _SCREENSHOT})
    payload, notices = await chat(ctx, **case)
    assert "images" not in payload and notices == []
