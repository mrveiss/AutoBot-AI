# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One canonical image part: who may be sent it, what each provider really sends for it, and how it is counted.

1. The gate: an image goes to a local model or to the one selected provider, and only to a model that reads it. The
   address a provider calls says whether it is local.
2. The wire: every provider is driven with the same request up to its own client, which is replaced by a recorder that
   refuses the call once it has the payload, so the assertions are about the request that would be sent.
3. Everything around it: an image counts as one fixed token cost, is never cached, and never appears in a trace or in
   a response's stored metadata.
4. The helpers that read message content, whatever its shape.
"""

from __future__ import annotations

import base64
import importlib
import inspect
import json
import sys
from types import ModuleType, SimpleNamespace
from typing import AsyncIterator, List
from unittest.mock import AsyncMock, MagicMock

import anthropic
import pytest

from autobot_shared import message_content as mc
from autobot_shared.message_content import IMAGE_TOKEN_ESTIMATE, image_part
from autobot_shared.ssot_constants import MISTRAL_NEMO
from autobot_shared.ssot_hosted_models import HUGGINGFACE_LLAMA32_3B_INSTRUCT, hosted_default_model
from autobot_shared.url_safety import LOOPBACK, PRIVATE, PUBLIC
from llm_shared import model_param_registry, provider_egress
from llm_shared.allowed_providers import only_external
from llm_shared.base_provider import BaseProvider
from llm_shared.model_param_registry import apply_prompt_prefix
from llm_shared.models import LLMRequest, LLMResponse, LLMSettings
from llm_shared.observability import tracing_policy
from llm_shared.provider_egress import IMAGE_REFUSED_KEY, ImageInputRefused, assert_request_allowed
from llm_shared.providers.anthropic import AnthropicProvider
from llm_shared.providers.anthropic_format import split_system_and_chat
from llm_shared.providers.bedrock import BedrockProvider
from llm_shared.providers.huggingface import HuggingFaceProvider
from llm_shared.providers.mistral import MistralProvider
from llm_shared.providers.ollama import OllamaRequestExecutor, _as_ollama_message
from llm_shared.providers.ollama_provider import OllamaProvider
from llm_shared.providers.openai import OpenAIProvider
from llm_shared.providers.vertexai import VertexAIProvider
from llm_shared.providers.vllm_base import VLLMBaseProvider
from llm_shared.tiered_routing.complexity_scorer import TaskComplexityScorer
from llm_shared.tiered_routing.tier_config import TierConfig
from llm_shared.token_budget import _estimate_request_tokens
from testkit.real_llm_service import load_real_llm_service

# --- 1. the gate ---------------------------------------------------------------------------------------------------


class _Probe(BaseProvider):
    """Records whether its SDK-facing methods ran."""

    def __init__(self, name: str, settings=None) -> None:
        super().__init__(settings=settings)
        self.provider_name = name
        self.sdk_calls = 0

    async def _chat_completion_impl(self, request: LLMRequest) -> LLMResponse:
        self.sdk_calls += 1
        return LLMResponse(content="ok", model="m", provider=self.provider_name, request_id=request.request_id)

    async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        self.sdk_calls += 1
        yield "chunk"

    async def is_available(self) -> bool:
        return True

    async def list_models(self) -> List[str]:
        return []


def _text_request() -> LLMRequest:
    return LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="m")


class _Seeing(_Probe):
    """A provider whose every model reads images."""

    image_input = True

    async def reads_images(self, request: LLMRequest) -> bool:
        return True


def _image_request() -> LLMRequest:
    content = [{"type": "text", "text": "what is this?"}, image_part("aGk=")]
    return LLMRequest(messages=[{"role": "user", "content": content}], model_name="m")


async def _answers(provider: _Probe) -> tuple[LLMResponse, list[str]]:
    """What a call and a stream each give for a request with an image; a refused stream gives no chunk."""
    response = await provider.chat_completion(_image_request())
    try:
        return response, [chunk async for chunk in provider.stream_completion(_image_request())]
    except ImageInputRefused:
        return response, []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["anthropic", "openai", "custom_openai", "huggingface"])
async def test_an_image_is_not_sent_to_a_hosted_provider_nobody_selected(name):
    provider = _Seeing(name)
    response, chunks = await _answers(provider)
    assert response.metadata[IMAGE_REFUSED_KEY] is True and name in response.error
    assert chunks == [] and provider.sdk_calls == 0


@pytest.mark.asyncio
async def test_an_image_reaches_only_the_selected_hosted_provider():
    selected, other = _Seeing("anthropic"), _Seeing("openai")
    with only_external("anthropic"):
        (sent, chunks), (refused, no_chunks) = await _answers(selected), await _answers(other)
    assert sent.error is None and chunks == ["chunk"] and selected.sdk_calls == 2
    assert refused.metadata[IMAGE_REFUSED_KEY] is True and no_chunks == [] and other.sdk_calls == 0


class _SeeingAt(_Seeing):
    """One with an address of its own."""

    def _resolve_base_url(self) -> str:
        return "http://model-server.test"


def _points_to(monkeypatch, locality: str) -> None:
    """Every address a provider is asked about resolves to *locality* and is on no allowlist."""
    monkeypatch.setattr(provider_egress, "url_locality_async", AsyncMock(return_value=locality))
    monkeypatch.setattr(provider_egress, "resolve_url_addresses_async", AsyncMock(return_value=["an address"]))
    monkeypatch.setattr(provider_egress, "is_internal_origin", AsyncMock(return_value=False))


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["ollama", "custom_openai"])
@pytest.mark.parametrize("locality", [LOOPBACK, PRIVATE])
async def test_a_provider_at_a_private_address_gets_an_image_whoever_is_selected(monkeypatch, name, locality):
    _points_to(monkeypatch, locality)
    with only_external("anthropic"):
        response, chunks = await _answers(_SeeingAt(name))
    assert response.error is None and chunks == ["chunk"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["ollama", "custom_openai"])
async def test_a_provider_at_a_public_address_gets_an_image_only_when_it_is_selected(monkeypatch, name):
    _points_to(monkeypatch, PUBLIC)
    other, selected = _SeeingAt(name), _SeeingAt(name)
    with only_external("anthropic"):
        refused, no_chunks = await _answers(other)
    with only_external(name):
        sent, chunks = await _answers(selected)
    assert refused.metadata[IMAGE_REFUSED_KEY] is True and no_chunks == [] and other.sdk_calls == 0
    assert sent.error is None and chunks == ["chunk"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("address", "allowlisted"),
    [("http://0.0.0.0:11434", False), ("http://[::]:11434", False), ("http://model-server.test", True)],
)
async def test_an_address_the_switch_treats_as_internal_is_local_for_images_too(monkeypatch, address, allowlisted):
    """One definition for both: the unspecified address is this machine, and an allowlisted origin is internal."""
    _points_to(monkeypatch, PUBLIC)
    monkeypatch.setattr(provider_egress, "is_internal_origin", AsyncMock(return_value=allowlisted))
    monkeypatch.setattr(_SeeingAt, "_resolve_base_url", lambda self: address)
    with only_external("anthropic"):
        response, chunks = await _answers(_SeeingAt("ollama"))
    assert response.error is None and chunks == ["chunk"]
    assert await provider_egress._endpoint_is_external(address) is False


@pytest.mark.asyncio
async def test_a_local_provider_without_an_address_of_its_own_is_known_by_name():
    response, chunks = await _answers(_Seeing("ollama"))
    assert response.error is None and chunks == ["chunk"]


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["https://pictures.example.test/a.png", "data:text/plain;base64,aGk="])
async def test_an_image_that_is_not_embedded_reaches_no_provider(url):
    provider = _Seeing("openai")
    request = LLMRequest(messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}])
    with only_external("openai"):
        response = await provider.chat_completion(request)
    assert response.metadata[IMAGE_REFUSED_KEY] is True and "must be embedded" in response.error
    assert url not in response.error and provider.sdk_calls == 0


@pytest.mark.asyncio
async def test_an_image_inside_a_tool_result_passes_the_same_gate():
    provider = _Seeing("openai")
    result = {"type": "tool_result", "tool_use_id": "t1", "content": [image_part("aGk=")]}
    response = await provider.chat_completion(LLMRequest(messages=[{"role": "user", "content": [result]}]))
    assert response.metadata[IMAGE_REFUSED_KEY] is True and provider.sdk_calls == 0


@pytest.mark.asyncio
async def test_a_provider_that_says_nothing_about_images_gets_none():
    """Contrast: the default of the base class is text only, so a new provider cannot drop an image silently."""
    provider = _Probe("ollama")
    response, chunks = await _answers(provider)
    assert response.metadata[IMAGE_REFUSED_KEY] is True and chunks == [] and provider.sdk_calls == 0


@pytest.mark.asyncio
async def test_a_request_without_an_image_is_not_judged_by_the_image_rule():
    provider = _Probe("anthropic")
    response = await provider.chat_completion(_text_request())
    assert response.error is None and IMAGE_REFUSED_KEY not in response.metadata


# --- 2. the wire ---------------------------------------------------------------------------------------------------

_PIXELS = b"\x89PNG not really"
_B64 = base64.b64encode(_PIXELS).decode("ascii")
_TEXT = {"type": "text", "text": "what is this?"}
_MESSAGES = [
    {"role": "system", "content": "Be brief."},
    {"role": "user", "content": [_TEXT, image_part(_B64)]},
]
_ANTHROPIC_BLOCK = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": _B64}}
_STOP = RuntimeError("stopped after the payload was recorded")
_NOVA = "us.amazon.nova-pro-v1:0"


def _request(model: str, **metadata) -> LLMRequest:
    return LLMRequest(messages=_MESSAGES, model_name=model, metadata={"enable_prompt_cache": False, **metadata})


async def _send(provider, request: LLMRequest) -> None:
    """The gate every completion passes, then the provider's own send, with this provider selected."""
    with only_external(provider.provider_name):
        await assert_request_allowed(provider, request)
        await provider._chat_completion_impl(request)


def _openai_client() -> MagicMock:
    client = MagicMock()
    client.chat.completions.create = AsyncMock(side_effect=_STOP)
    return client


@pytest.mark.asyncio
async def test_openai_gets_the_part_as_it_is(monkeypatch) -> None:
    """The canonical part is this API's own shape: the gate lets it through and nothing converts it."""
    provider, client = OpenAIProvider(settings={"api_key": "k"}), _openai_client()
    monkeypatch.setattr(provider, "_request_client", AsyncMock(return_value=client))
    await _send(provider, _request(hosted_default_model("openai")))
    assert client.chat.completions.create.call_args.kwargs["messages"] == _MESSAGES


@pytest.mark.asyncio
async def test_mistral_gets_the_part_as_it_is(monkeypatch) -> None:
    provider, client = MistralProvider(settings={"api_key": "k"}), _openai_client()
    monkeypatch.setattr(provider, "_ensure_client", lambda: client)
    await _send(provider, _request(hosted_default_model("mistral")))
    assert client.chat.completions.create.call_args.kwargs["messages"] == _MESSAGES


@pytest.mark.asyncio
async def test_huggingface_gets_the_part_as_it_is(monkeypatch) -> None:
    http = SimpleNamespace(post=AsyncMock(side_effect=_STOP))
    module = importlib.import_module("llm_shared.providers.huggingface")
    monkeypatch.setattr(module, "get_http_client", lambda: http)
    provider = HuggingFaceProvider(settings={"api_token": "k"})
    monkeypatch.setattr(provider, "_signed_in_token", AsyncMock(return_value=None))
    await _send(provider, _request("Qwen/Qwen2.5-VL-7B-Instruct"))
    assert http.post.call_args.kwargs["json"]["messages"] == _MESSAGES


@pytest.mark.asyncio
async def test_anthropic_gets_an_image_block_and_no_raw_temperature(monkeypatch) -> None:
    provider, client = AnthropicProvider(settings={"api_key": "k"}), MagicMock()
    client.messages.create = AsyncMock(side_effect=_STOP)
    monkeypatch.setattr(provider, "_request_client", AsyncMock(return_value=client))
    await _send(provider, _request(hosted_default_model("anthropic")))
    sent = client.messages.create.call_args.kwargs
    assert sent["messages"] == [{"role": "user", "content": [_TEXT, _ANTHROPIC_BLOCK]}]
    assert sent["system"] == "Be brief."
    assert "temperature" not in sent and "temperature" in sent["extra_body"]
    inspect.signature(anthropic.resources.messages.messages.AsyncMessages.create).bind(self=object(), **sent)


@pytest.mark.asyncio
async def test_claude_on_vertex_gets_an_image_block(monkeypatch) -> None:
    provider, client = VertexAIProvider(settings={}), MagicMock()
    client.messages.create = AsyncMock(side_effect=_STOP)
    monkeypatch.setattr(provider, "_ensure_anthropic_vertex_client", lambda: client)
    provider._anthropic_vertex_client = client
    request = _request(hosted_default_model("anthropic"))
    with only_external(provider.provider_name):
        await assert_request_allowed(provider, request)
        await provider._claude_chat_completion(request)
    assert client.messages.create.call_args.kwargs["messages"][0]["content"] == [_TEXT, _ANTHROPIC_BLOCK]


def test_gemini_gets_the_decoded_bytes_as_inline_data(monkeypatch) -> None:
    sdk = ModuleType("vertexai.generative_models")
    sdk.Content = SimpleNamespace
    sdk.Part = SimpleNamespace(from_text=lambda text: text, from_data=lambda data, mime_type: (mime_type, data))
    parent = ModuleType("vertexai")
    parent.generative_models = sdk
    monkeypatch.setitem(sys.modules, "vertexai", parent)
    monkeypatch.setitem(sys.modules, "vertexai.generative_models", sdk)
    system, contents = VertexAIProvider(settings={})._build_gemini_contents(_MESSAGES)
    assert system == "Be brief."
    assert [(c.role, c.parts) for c in contents] == [("user", ["what is this?", ("image/png", _PIXELS)])]


async def _bedrock_body(monkeypatch, model: str) -> dict:
    provider, client = BedrockProvider(settings={}), MagicMock()
    client.invoke_model.side_effect = _STOP
    monkeypatch.setattr(provider, "_ensure_runtime_client", lambda *a, **k: client)
    await _send(provider, _request(model))
    return json.loads(client.invoke_model.call_args.kwargs["body"])


@pytest.mark.asyncio
async def test_claude_on_bedrock_gets_an_image_block(monkeypatch) -> None:
    body = await _bedrock_body(monkeypatch, hosted_default_model("bedrock"))
    assert body["messages"] == [{"role": "user", "content": [_TEXT, _ANTHROPIC_BLOCK]}]


@pytest.mark.asyncio
async def test_nova_on_bedrock_gets_its_own_image_block(monkeypatch) -> None:
    body = await _bedrock_body(monkeypatch, _NOVA)
    image = {"image": {"format": "png", "source": {"bytes": _B64}}}
    assert body["messages"] == [{"role": "user", "content": [{"text": "what is this?"}, image]}]
    assert body["system"] == [{"text": "Be brief."}]
    in_parts = LLMRequest(messages=[{"role": "system", "content": [_TEXT]}])  # a system message takes text only
    assert BedrockProvider(settings={})._build_nova_request(in_parts)["system"] == [{"text": "what is this?"}]


def test_ollama_gets_text_with_the_raw_base64_beside_it() -> None:
    manager = MagicMock()
    manager.should_use_streaming.return_value = False
    executor = OllamaRequestExecutor(settings=LLMSettings(_env_file=None), streaming_manager=manager)
    data = executor.build_request_data(_request("m"), "m", use_streaming=False)
    assert data["messages"] == [_MESSAGES[0], {"role": "user", "content": "what is this?", "images": [_B64]}]


def test_ollama_gets_the_images_a_message_lists_and_then_those_of_its_parts() -> None:
    message = {"role": "user", "content": [image_part("Qg=="), _TEXT, image_part("Qw==")], "images": ["QQ=="]}
    assert _as_ollama_message(message)["images"] == ["QQ==", "Qg==", "Qw=="]
    assert _as_ollama_message({**message, "content": "look"}) == {**message, "content": "look"}


def _tool_result(image: dict) -> dict:
    return {"type": "tool_result", "tool_use_id": "t1", "content": [_TEXT, image]}


def test_an_image_inside_a_tool_result_reaches_each_wire_format() -> None:
    content = [_tool_result(image_part(_B64))]
    message = {"role": "user", "content": content}
    assert split_system_and_chat([message])[1] == [{"role": "user", "content": [_tool_result(_ANTHROPIC_BLOCK)]}]
    nova = BedrockProvider(settings={})._build_nova_request(LLMRequest(messages=[message]))
    assert nova["messages"][0]["content"] == [
        {"text": "what is this?"},
        {"image": {"format": "png", "source": {"bytes": _B64}}},
    ]
    part = SimpleNamespace(from_text=lambda text: text, from_data=lambda data, mime_type: (mime_type, data))
    assert VertexAIProvider._gemini_parts(part, content) == ["what is this?", ("image/png", _PIXELS)]
    assert _as_ollama_message(message)["images"] == [_B64]


# --- a model that cannot read an image -------------------------------------------------------------------------------


def _ollama(monkeypatch, *, reads: bool) -> OllamaProvider:
    async def _supports(model: str, endpoint: str) -> bool:
        return reads

    _points_to(monkeypatch, LOOPBACK)
    module = importlib.import_module("llm_shared.providers.ollama_provider")
    monkeypatch.setattr(module, "resolve_model_supports_vision", _supports)
    return OllamaProvider(settings={"base_url": "http://ollama.test"})


@pytest.mark.asyncio
async def test_ollama_reads_an_image_when_the_runtime_says_the_model_does(monkeypatch) -> None:
    await assert_request_allowed(_ollama(monkeypatch, reads=True), _request("any-name"))


@pytest.mark.parametrize(
    ("make", "model"),
    [
        pytest.param(lambda mp: _ollama(mp, reads=False), "any-name", id="ollama-model-without-vision"),
        pytest.param(lambda mp: MistralProvider(settings={"api_key": "k"}), MISTRAL_NEMO, id="mistral-text-model"),
        pytest.param(
            lambda mp: HuggingFaceProvider(settings={}), HUGGINGFACE_LLAMA32_3B_INSTRUCT, id="huggingface-text-model"
        ),
        pytest.param(lambda mp: BedrockProvider(settings={}), "us.amazon.nova-micro-v1:0", id="nova-text-model"),
        pytest.param(
            lambda mp: BedrockProvider(settings={}), "meta.llama3-2-90b-vision-instruct-v1:0", id="bedrock-text-body"
        ),
        pytest.param(lambda mp: VLLMBaseProvider(settings={"model": "llava"}), "llava", id="vllm-text-prompt"),
    ],
)
@pytest.mark.asyncio
async def test_an_image_for_a_model_that_cannot_read_it_is_refused_before_the_send(monkeypatch, make, model) -> None:
    provider = make(monkeypatch)
    sent = AsyncMock()
    monkeypatch.setattr(provider, "_chat_completion_impl", sent)
    with only_external(provider.provider_name):
        response = await provider.chat_completion(_request(model))
    assert response.content == "" and response.metadata[IMAGE_REFUSED_KEY] is True
    assert "The image was not sent" in response.error and provider.provider_name in response.error
    sent.assert_not_awaited()


@pytest.mark.asyncio
async def test_ollama_refuses_an_image_for_a_request_rendered_into_one_text_prompt(monkeypatch) -> None:
    response = await _ollama(monkeypatch, reads=True).chat_completion(_request("any-name", chat_template="chatml"))
    assert response.metadata[IMAGE_REFUSED_KEY] is True


# --- 3. everything around it ---------------------------------------------------------------------------------------

_LARGE_B64 = "iVBORw0=" * 2000
_QUESTION = "What does the page in this picture ask for? " * 20
_PARTS = [{"type": "text", "text": _QUESTION}, image_part(_LARGE_B64)]


def _messages(content) -> list[dict]:
    return [{"role": "system", "content": "Be brief."}, {"role": "user", "content": content}]


def _with_and_without(measure) -> int:
    """How much more *measure* says for the same text with an image beside it."""
    return measure(_messages(_PARTS)) - measure(_messages(_QUESTION.strip()))


def test_the_token_budget_adds_a_fixed_cost_per_image() -> None:
    assert _with_and_without(lambda m: _estimate_request_tokens(LLMRequest(messages=m))) == IMAGE_TOKEN_ESTIMATE


def test_the_complexity_scorer_reads_the_text_and_adds_a_fixed_cost_per_image() -> None:
    scorer = TaskComplexityScorer(TierConfig())
    assert _with_and_without(scorer.estimate_input_tokens) == IMAGE_TOKEN_ESTIMATE
    with_image, text_only = scorer.score(_messages(_PARTS)), scorer.score(_messages(_QUESTION.strip()))
    assert with_image.factors == text_only.factors != {}


def test_the_service_compresses_text_and_leaves_parts_alone() -> None:
    service = load_real_llm_service().LLMService(registry=MagicMock())
    service._prompt_compressor = MagicMock()
    service._prompt_compressor.compress.return_value = MagicMock(compressed_text="short")
    sent = service._compress_messages([{"role": "user", "content": _QUESTION}, {"role": "user", "content": _PARTS}])
    assert [message["content"] for message in sent] == ["short", _PARTS]


def test_a_models_prompt_prefix_becomes_a_part_of_its_own(monkeypatch) -> None:
    monkeypatch.setattr(model_param_registry, "get_prompt_prefix", lambda model: "Think first.")
    _, user = apply_prompt_prefix("m", _messages(_PARTS))
    assert user["content"] == [{"type": "text", "text": "Think first."}, *_PARTS]


def test_a_request_with_an_image_is_not_cached() -> None:
    rule = load_real_llm_service().LLMService._is_cacheable
    service = MagicMock(_response_cache=object())
    assert rule(service, LLMRequest(messages=_messages(_QUESTION)), 0.0, True)
    assert not rule(service, LLMRequest(messages=_messages(_PARTS)), 0.0, True)


def test_a_trace_with_content_switched_on_still_holds_no_image(monkeypatch) -> None:
    monkeypatch.setattr(tracing_policy, "include_content", lambda: True)
    monkeypatch.setattr(tracing_policy, "_outbound", lambda value: value)
    traced = tracing_policy.trace_messages(_messages(_PARTS))
    assert _LARGE_B64 not in repr(traced) and _QUESTION in repr(traced)


def test_a_responses_metadata_keeps_the_messages_without_the_image() -> None:
    provider = OpenAIProvider(settings={"api_key": "k"})
    kept = provider._build_provider_metadata("m", {"model": "m", "messages": _messages(_PARTS)})["api_kwargs_applied"]
    assert kept["model"] == "m" and _QUESTION in repr(kept) and _LARGE_B64 not in repr(kept)


@pytest.mark.asyncio
async def test_the_outbound_adapter_counts_an_image_and_reads_only_the_text() -> None:
    from utils.claude_api_integration import AutoBotClaudeAPIAdapter

    AutoBotClaudeAPIAdapter.reset_instance()
    adapter = AutoBotClaudeAPIAdapter()
    adapter.ensure_initialized = AsyncMock()
    adapter._rate_limit_gate = AsyncMock(return_value=True)
    adapter.manager = MagicMock(is_running=True)
    adapter.manager._optimize_messages_if_enabled = AsyncMock(side_effect=lambda messages: messages)
    request = LLMRequest(messages=_messages(_PARTS))
    try:
        await adapter.optimize_request(request)
    finally:
        AutoBotClaudeAPIAdapter.reset_instance()
    text = adapter._rate_limit_gate.await_args.args[0]
    assert _QUESTION.strip() in text and _LARGE_B64 not in text
    recorded = adapter.manager.rate_limiter.record_request.call_args.args[0]
    assert recorded == len(text) + IMAGE_TOKEN_ESTIMATE * 4


@pytest.mark.asyncio
async def test_the_outbound_payload_optimizer_leaves_parts_alone() -> None:
    from utils.claude_api_integration import ClaudeAPIBatchManager

    manager = MagicMock(_optimize_payload_if_enabled=AsyncMock(return_value="short"))
    sent = await ClaudeAPIBatchManager._optimize_messages_if_enabled(manager, _messages(_PARTS))
    assert [message["content"] for message in sent] == ["short", _PARTS]


# --- 4. reading message content --------------------------------------------------------------------------------------

_READ_PARTS = [{"type": "text", "text": "what is this?"}, mc.image_part(_LARGE_B64)]
_READ_MESSAGES = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": _READ_PARTS}]


def test_the_canonical_part_is_an_embedded_image_and_reads_back() -> None:
    part = mc.image_part(_LARGE_B64, "image/jpeg")
    assert part["type"] == "image_url"
    assert part["image_url"]["url"] == f"data:image/jpeg;base64,{_LARGE_B64}"
    assert mc.image_data(part) == ("image/jpeg", _LARGE_B64)


def test_an_anthropic_image_block_reads_the_same_way() -> None:
    block = {"type": "image", "source": {"type": "base64", "media_type": "image/webp", "data": _LARGE_B64}}
    assert mc.is_image_part(block)
    assert mc.image_data(block) == ("image/webp", _LARGE_B64)


@pytest.mark.parametrize("url", ["https://pictures.example.test/a.png", "data:text/plain;base64,aGk=", ""])
def test_an_image_that_is_not_embedded_is_refused(url: str) -> None:
    with pytest.raises(ValueError, match="embedded"):
        mc.image_data({"type": "image_url", "image_url": {"url": url}})


def test_an_image_is_read_from_the_field_that_is_sent() -> None:
    """A part may hold more than the field of its own type; only that field reaches a provider."""
    source, remote = {"type": "base64", "data": _LARGE_B64}, "https://pictures.example.test/a.png"
    with pytest.raises(ValueError, match="embedded"):
        mc.image_data({"type": "image_url", "image_url": {"url": remote}, "source": source})
    with pytest.raises(ValueError, match="embedded"):
        mc.image_data({"type": "image", "source": {**source, "type": "url", "url": remote}})
    with pytest.raises(ValueError, match="embedded"):
        mc.image_data({"type": "image", "image_url": {"url": f"data:image/png;base64,{_LARGE_B64}"}})


@pytest.mark.parametrize(
    ("content", "text"),
    [
        ("plain ", "plain "),
        (_READ_PARTS, "what is this?"),
        (None, ""),
        (False, ""),
        ([{"type": "text", "text": None}], ""),
    ],
)
def test_content_text_reads_every_shape_of_content(content, text: str) -> None:
    assert mc.content_text(content) == text


def test_an_image_counts_as_the_same_cost_whatever_its_size() -> None:
    small, large = (mc.content_chars([mc.image_part(data)]) for data in ("aGk=", _LARGE_B64))
    assert small == large == mc.IMAGE_TOKEN_ESTIMATE * 4
    assert mc.content_chars("four") == 4


def test_images_are_counted_as_parts_and_in_a_messages_own_list() -> None:
    assert mc.image_count(_READ_MESSAGES) == 1
    assert mc.image_count([{"role": "user", "content": "look", "images": [_LARGE_B64, _LARGE_B64]}]) == 2
    assert mc.image_count([{"role": "user", "content": "no image"}]) == 0
    assert mc.image_tokens(_READ_MESSAGES) == mc.IMAGE_TOKEN_ESTIMATE


def test_an_image_inside_a_tool_result_is_counted_and_left_out_like_any_other() -> None:
    nested = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": _READ_PARTS}]}]
    assert mc.image_count(nested) == 1
    assert mc.content_chars(nested[0]["content"]) == mc.IMAGE_TOKEN_ESTIMATE * 4
    (kept,) = mc.messages_without_images(nested)
    assert _LARGE_B64 not in repr(kept)
    assert kept["content"][0]["content"] == [_READ_PARTS[0], {"type": "text", "text": mc.IMAGE_OMITTED}]
    assert mc.image_count(nested) == 1


def test_messages_without_images_keep_everything_else_and_leave_the_original_alone() -> None:
    kept = mc.messages_without_images([*_READ_MESSAGES, {"role": "user", "content": "b", "images": [_LARGE_B64]}])
    assert _LARGE_B64 not in repr(kept)
    assert kept[0] == _READ_MESSAGES[0]
    assert kept[1]["content"] == [_READ_PARTS[0], {"type": "text", "text": mc.IMAGE_OMITTED}]
    assert kept[2] == {"role": "user", "content": "b"}
    assert mc.image_count(_READ_MESSAGES) == 1
