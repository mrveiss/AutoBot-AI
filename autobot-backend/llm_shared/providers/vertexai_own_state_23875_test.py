# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every Vertex AI provider object sends with its own project, location and credentials (#23875).

The stand-in SDK keeps what the real one keeps: ``vertexai.init`` writes one state for the process, a
``GenerativeModel`` reads project and location from it when it is built, and the credentials only when its first
request creates the client. A ``PredictionServiceAsyncClient`` uses exactly what it was given.
"""

from __future__ import annotations

import asyncio
import enum
import functools
import importlib
import sys
import threading
from types import ModuleType, SimpleNamespace

import pytest

from autobot_shared.ssot_claude_models import CLAUDE_VERTEX_IDS
from llm_shared.models import LLMRequest
from llm_shared.providers.vertexai import VertexAIProvider

# The module itself: under the test conftest, `from llm_shared.providers import vertexai` can yield the stubbed SDK.
vmod = importlib.import_module("llm_shared.providers.vertexai")

_MODEL = "m"
_TIMEOUT_S = 10
_CLAUDE = next(iter(CLAUDE_VERTEX_IDS.values()))


class _TextPart:
    def __init__(self, text: str) -> None:
        self.text = text

    def __contains__(self, name: str) -> bool:
        return name == "text"


class _Finish(enum.IntEnum):
    """``Candidate.FinishReason`` of the SDK, the values used here."""

    FINISH_REASON_UNSPECIFIED = 0
    STOP = 1
    MAX_TOKENS = 2
    SAFETY = 3


class _Blocked(enum.IntEnum):
    """``PromptFeedback.BlockedReason`` of the SDK, the values used here."""

    BLOCKED_REASON_UNSPECIFIED = 0
    SAFETY = 1


def _candidate(parts: list, finish: _Finish) -> SimpleNamespace:
    return SimpleNamespace(content=SimpleNamespace(parts=parts), finish_reason=finish)


def _answer(candidates: list, blocked: _Blocked = _Blocked.BLOCKED_REASON_UNSPECIFIED) -> SimpleNamespace:
    return SimpleNamespace(
        candidates=candidates,
        prompt_feedback=SimpleNamespace(block_reason=blocked),
        usage_metadata=SimpleNamespace(prompt_token_count=3, candidates_token_count=4),
    )


def _response(text: str = "hi", finish: _Finish = _Finish.STOP) -> SimpleNamespace:
    answer = _answer([_candidate([_TextPart(text)], finish)])
    answer.text = text  # what the old GenerativeModel path read
    return answer


class _Sdk:
    """The process-wide state of the SDK, and what was sent: ``(model path, host, credentials)`` per request."""

    def __init__(self) -> None:
        self.project = self.location = self.credentials = None
        self.sent: list[tuple] = []
        self.bodies: list[dict] = []
        self.opened = self.closed = 0
        self.answer = _response()
        self.chunks = [_response("one", _Finish.FINISH_REASON_UNSPECIFIED), _response("two")]
        self.after_init: threading.Barrier | None = None
        self.in_flight: asyncio.Barrier | None = None

    def init(self, *, project=None, location=None, credentials=None) -> None:
        self.project = project or self.project
        self.location = location or self.location
        self.credentials = credentials or self.credentials
        if self.after_init is not None:
            self.after_init.wait()

    async def receive(self, request: dict, host: str, credentials: object) -> None:
        self.sent.append((request["model"], host, credentials))
        self.bodies.append(request)
        if self.in_flight is not None:
            await self.in_flight.wait()


def _client_class(sdk: _Sdk) -> type:
    class PredictionServiceAsyncClient:
        def __init__(self, *, credentials=None, client_options=None) -> None:
            asyncio.get_running_loop()  # the real channel belongs to the running loop
            self._sent_with = (client_options["api_endpoint"], credentials)
            sdk.opened += 1

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc) -> None:
            sdk.closed += 1

        async def generate_content(self, *, request):
            await sdk.receive(request, *self._sent_with)
            return sdk.answer

        async def stream_generate_content(self, *, request):
            await sdk.receive(request, *self._sent_with)

            async def chunks():
                for chunk in sdk.chunks:
                    yield chunk

            return chunks()

    return PredictionServiceAsyncClient


def _generative_model_class(sdk: _Sdk, client_cls: type) -> type:
    class GenerativeModel:
        def __init__(self, name: str, **_kwargs) -> None:
            self._location = sdk.location
            self._path = f"projects/{sdk.project}/locations/{sdk.location}/publishers/google/models/{name}"

        @functools.cached_property
        def _client(self):
            host = f"{self._location}-aiplatform.googleapis.com"
            return client_cls(credentials=sdk.credentials, client_options={"api_endpoint": host})

        async def generate_content_async(self, _contents, generation_config=None, stream=False):
            call = self._client.stream_generate_content if stream else self._client.generate_content
            return await call(request={"model": self._path})

    return GenerativeModel


@pytest.fixture
def sdk(monkeypatch) -> _Sdk:
    """The stand-in SDK, installed; the vault holds no service account."""
    state = _Sdk()
    client_cls = _client_class(state)
    modules = {
        "vertexai": {"init": state.init},
        "vertexai.generative_models": {
            "GenerativeModel": _generative_model_class(state, client_cls),
            "GenerationConfig": SimpleNamespace,
            "Content": SimpleNamespace,
            "Part": SimpleNamespace(from_text=_TextPart),
        },
        "google.cloud.aiplatform_v1": {"PredictionServiceAsyncClient": client_cls},
    }
    for name, content in modules.items():
        module = ModuleType(name)
        vars(module).update(content)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(vmod, "resolve_provider_key", lambda *_a: "")
    return state


def _provider(project: str, location: str) -> tuple[VertexAIProvider, tuple]:
    """A provider with its own three values, and the ``sent`` entry that shows them."""
    provider = VertexAIProvider({"project": project, "location": location})
    provider._credentials = object()
    path = f"projects/{project}/locations/{location}/publishers/google/models/{_MODEL}"
    return provider, (path, f"{location}-aiplatform.googleapis.com", provider._credentials)


def _request(**kwargs) -> LLMRequest:
    return LLMRequest(**{"messages": [{"role": "user", "content": "hi"}], "model_name": _MODEL, **kwargs})


async def _chat(provider: VertexAIProvider) -> None:
    response = await provider._chat_completion_impl(_request())
    assert not response.error
    assert response.content == "hi"


async def _stream(provider: VertexAIProvider) -> None:
    assert [chunk async for chunk in provider.stream_completion(_request())] == ["one", "two"]


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_chat, _stream])
async def test_two_objects_used_alternately_send_with_their_own_values(sdk, call):
    first, first_sent = _provider("p1", "us-central1")
    second, second_sent = _provider("p2", "europe-west4")

    for provider in (first, second, first, second):
        await call(provider)

    assert sdk.sent == [first_sent, second_sent, first_sent, second_sent]
    assert (sdk.project, sdk.location, sdk.credentials) == (None, None, None)  # nothing set for the process
    assert sdk.opened == sdk.closed == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [_chat, _stream])
async def test_overlapping_requests_send_with_their_own_values(sdk, call):
    """Both requests are under way before either is answered: ``in_flight`` alone proves the overlap.

    ``after_init`` is only there for the old SDK path, which this provider no longer takes: it made both
    ``vertexai.init`` calls finish before either request was sent, so that path fails here every time.
    """
    first, first_sent = _provider("p1", "us-central1")
    second, second_sent = _provider("p2", "europe-west4")
    sdk.after_init = threading.Barrier(2, timeout=_TIMEOUT_S)
    sdk.in_flight = asyncio.Barrier(2)

    await asyncio.wait_for(asyncio.gather(call(first), call(second)), _TIMEOUT_S)

    assert sorted(sdk.sent, key=lambda entry: entry[0]) == [first_sent, second_sent]


@pytest.mark.asyncio
async def test_an_open_stream_does_not_change_another_objects_next_request(sdk):
    first, first_sent = _provider("p1", "us-central1")
    second, second_sent = _provider("p2", "europe-west4")
    await _chat(first)
    stream = second.stream_completion(_request())
    assert await anext(stream) == "one"

    await _chat(first)

    assert [chunk async for chunk in stream] == ["two"]
    assert sdk.sent == [first_sent, second_sent, first_sent]


@pytest.mark.asyncio
async def test_a_changed_vault_value_applies_to_the_next_request(sdk, monkeypatch):
    provider = VertexAIProvider({"project": "p1", "location": "us-central1"})
    built = {"key-1": object(), "key-2": object()}
    monkeypatch.setattr(VertexAIProvider, "_build_credentials", staticmethod(built.get))
    for key in built:
        monkeypatch.setattr(vmod, "resolve_provider_key", lambda *_a, key=key: key)
        await _chat(provider)

    assert [credentials for _path, _host, credentials in sdk.sent] == list(built.values())


@pytest.mark.asyncio
async def test_the_request_carries_the_conversation_and_its_limits(sdk):
    provider, _sent = _provider("p1", "us-central1")
    messages = [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "bye"},
    ]

    response = await provider._chat_completion_impl(_request(messages=messages, max_tokens=9, temperature=0.5))

    body = sdk.bodies[0]
    assert body["system_instruction"] == {"parts": [{"text": "be brief"}]}
    assert body["contents"] == [
        {"role": "user", "parts": [{"text": "hi"}]},
        {"role": "model", "parts": [{"text": "hello"}]},
        {"role": "user", "parts": [{"text": "bye"}]},
    ]
    assert body["generation_config"] == {"max_output_tokens": 9, "temperature": 0.5}
    assert response.usage == {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "reasons"),
    [
        (_answer([], _Blocked.SAFETY), "finish_reason=none, block_reason=SAFETY"),
        (_answer([_candidate([], _Finish.SAFETY)]), "finish_reason=SAFETY"),
        (_answer([_candidate([], _Finish.MAX_TOKENS)]), "finish_reason=MAX_TOKENS"),
    ],
)
async def test_an_answer_without_text_is_an_error_that_names_the_reason(sdk, answer, reasons):
    provider, _sent = _provider("p1", "us-central1")
    sdk.answer = answer

    error = (await provider._chat_completion_impl(_request())).error

    assert reasons in error
    assert "probably blocked" not in error
    assert sdk.opened == sdk.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "last",
    [_answer([_candidate([], _Finish.STOP)]), _answer([_candidate([], _Finish.MAX_TOKENS)]), _answer([])],
    ids=["stop", "max-tokens", "usage-only"],
)
async def test_a_last_chunk_without_text_does_not_break_the_stream(sdk, last):
    provider, _sent = _provider("p1", "us-central1")
    sdk.chunks.append(last)

    await _stream(provider)

    assert sdk.opened == sdk.closed == 1


@pytest.mark.asyncio
async def test_a_stream_without_any_text_is_an_error(sdk):
    provider, _sent = _provider("p1", "us-central1")
    sdk.chunks[:] = [_answer([_candidate([], _Finish.MAX_TOKENS)])]

    with pytest.raises(ValueError, match="without any text"):
        await _stream(provider)

    assert sdk.opened == sdk.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "last",
    [_answer([_candidate([], _Finish.SAFETY)]), _answer([], _Blocked.SAFETY)],
    ids=["answer-blocked", "prompt-blocked"],
)
async def test_a_stream_blocked_for_safety_is_an_error(sdk, last):
    provider, _sent = _provider("p1", "us-central1")
    sdk.chunks.append(last)

    with pytest.raises(ValueError, match="SAFETY"):
        await _stream(provider)

    assert sdk.opened == sdk.closed == 1


@pytest.mark.asyncio
async def test_a_missing_project_names_the_setting_that_is_read(sdk, monkeypatch):
    provider, _sent = _provider("p1", "us-central1")
    monkeypatch.setattr(provider, "_resolve_project", lambda: "")

    assert "Set project in the provider settings" in (await provider._chat_completion_impl(_request())).error


@pytest.mark.parametrize(
    ("location", "host"),
    [
        ("global", "aiplatform.googleapis.com"),
        ("eu", "aiplatform.eu.rep.googleapis.com"),
        ("us-central1", "us-central1-aiplatform.googleapis.com"),
    ],
)
def test_the_host_follows_the_location(location, host):
    provider = VertexAIProvider({"project": "p1", "location": location})

    assert vmod._gemini_endpoint(provider._gemini_model_path(_MODEL)) == host


@pytest.mark.parametrize("location", ["other.example.test:443#", "a b", ""])
def test_a_location_that_would_name_another_host_is_refused(location):
    with pytest.raises(ValueError, match="valid resource name"):
        vmod._gemini_endpoint(f"projects/p1/locations/{location}/publishers/google/models/{_MODEL}")


@pytest.mark.asyncio
async def test_without_the_sdk_the_provider_says_what_to_install(sdk, monkeypatch):
    monkeypatch.setitem(sys.modules, "google.cloud.aiplatform_v1", None)
    provider, _sent = _provider("p1", "us-central1")

    assert not await provider.is_available()
    with pytest.raises(ImportError, match="pip install google-cloud-aiplatform"):
        await provider._chat_completion_impl(_request())


@pytest.mark.asyncio
async def test_two_objects_send_claude_calls_with_their_own_values(sdk, monkeypatch):
    sent: list[tuple] = []

    def client(*, project_id, region, credentials):
        async def create(**_kwargs):
            sent.append((project_id, region, credentials))
            usage = SimpleNamespace(input_tokens=1, output_tokens=1)
            return SimpleNamespace(content=[], usage=usage, stop_reason="end_turn", model=_CLAUDE)

        return SimpleNamespace(messages=SimpleNamespace(create=create))

    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(AsyncAnthropicVertex=client))
    first, second = _provider("p1", "us-central1")[0], _provider("p2", "europe-west4")[0]

    for provider in (first, second, first):
        assert not (await provider._chat_completion_impl(_request(model_name=_CLAUDE))).error

    own_first = ("p1", "us-central1", first._credentials)
    assert sent == [own_first, ("p2", "europe-west4", second._credentials), own_first]
