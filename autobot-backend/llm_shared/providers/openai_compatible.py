# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Shared base for providers speaking the OpenAI chat-completions dialect (#11517).

OpenAI, Groq, OpenRouter, CustomOpenAI, and NousPortal all speak the same
OpenAI-compatible Chat Completions API.  The request-building,
response-mapping, tool-call parsing, streaming, and model-listing flow lives
here exactly once; concrete subclasses supply only their genuine deltas:
client construction, credential/base-url resolution, default model, static
fallback model list, and provider-specific params.

Circuit-breaker protection lives in ``BaseProvider._guarded_completion``
(GH#11488) — ``_chat_completion_impl`` must not raise; errors travel via
``LLMResponse.error`` so the registry can perform fallback.
"""

from __future__ import annotations

import json
import time
from typing import Any, AsyncIterator, Dict, List, Sequence

from autobot_shared.logging_manager import get_logger
from llm_shared.models import UNSET_TOP_P, LLMRequest, LLMResponse, ToolCall
from llm_shared.structured_output import StructuredOutputMode, response_format_for_mode

from ..base_provider import BaseProvider
from ..provider_egress import assert_provider_call_allowed
from ..run_scoped_client import without_server_extras
from .cache_utils import sorted_for_cache
from .message_formatting import openai_function_tool_schemas
from .rotating_client import acquire_client, release_client

logger = get_logger(__name__)


class OpenAICompatibleProvider(BaseProvider):
    """
    Base implementation for any OpenAI-compatible chat-completions provider.

    Subclasses set the class attributes below and override the hook methods
    (``_resolve_api_key`` / ``_resolve_base_url`` / ``_create_client`` /
    ``_extra_params`` / ``_fallback_model_list``) only where their behavior
    genuinely differs from the shared flow.
    """

    #: Default model used when neither the request nor settings specify one.
    default_model: str = ""
    #: Static model list returned when the live models endpoint is unreachable.
    fallback_models: Sequence[str] = ()
    #: Whether ``top_p`` is forwarded to the API (Groq historically omits it).
    include_top_p: bool = True
    #: Whether payloads are normalised for prompt-cache determinism (#7368).
    sort_params_for_cache: bool = False
    #: Default ``max_tokens`` applied when the request does not set one.
    default_max_tokens: int | None = None
    #: Forward presence/frequency penalties supplied via ``metadata["api_kwargs"]``
    #: (historically honoured by OpenRouter and NousPortal only).
    forward_penalty_params: bool = False
    #: Error message raised when no API key can be resolved.
    missing_key_error: str = "API key not configured. Provide api_key in provider settings."
    #: #17305: the dialect carries ``response_format``, so every provider in
    #: this family honours ``structured_output`` at least as ``json_object``.
    #: A subclass raises this to ``JSON_SCHEMA`` only where that provider
    #: genuinely enforces a supplied schema -- the base stays at the mode the
    #: dialect guarantees rather than claiming one it cannot keep.
    structured_output_mode: StructuredOutputMode = StructuredOutputMode.JSON_OBJECT

    def __init__(self, settings: Dict[str, Any] | None = None) -> None:
        super().__init__(settings)
        self._api_key: str | None = None
        self._base_url: str | None = None
        self._client = None
        self._oauth_client = None  # #19241: base client for signed-in tokens

    # ------------------------------------------------------------------
    # Subclass hooks — override only genuine per-provider deltas
    # ------------------------------------------------------------------

    def _resolve_api_key(self) -> str | None:
        """Resolve the API key (subclasses add their config fallback chain)."""
        if self._api_key:
            return self._api_key
        self._api_key = self._get_setting("api_key")
        return self._api_key

    def _resolve_base_url(self) -> str | None:
        """Resolve the endpoint base URL, or None for the SDK default."""
        return self._get_setting("base_url")

    def _extra_params(self, request: LLMRequest) -> Dict[str, Any]:
        """Provider-specific params merged into the payload (e.g. #9017)."""
        return {}

    def _create_client(self):
        """Construct the async SDK client (Groq swaps in its own SDK)."""
        api_key = self._resolve_api_key()
        if not api_key:
            raise ValueError(self.missing_key_error)
        return self._create_client_for_key(api_key)

    def _create_client_for_key(self, api_key: str):
        """The OpenAI-SDK client for *api_key* (an API key or a signed-in bearer token, #19241)."""
        try:
            import openai
        except ImportError as exc:
            raise ImportError("openai package not installed. Run: pip install openai") from exc

        kwargs: Dict[str, Any] = {"api_key": api_key}
        base_url = self._resolve_base_url()
        if base_url:
            kwargs["base_url"] = base_url
        http_client = self._headroom_http_client(getattr(openai, "DefaultAsyncHttpxClient", None))
        if http_client is not None:
            kwargs["http_client"] = http_client  # #15026: harvest rate-limit headers
        return without_server_extras(openai.AsyncOpenAI(**kwargs), self.settings)

    def _fallback_model_list(self) -> List[str]:
        """Models reported when the live listing fails or comes back empty."""
        if self.fallback_models:
            return list(self.fallback_models)
        configured = self._default_model_name()
        return [configured] if configured else []

    # ------------------------------------------------------------------
    # Shared flow
    # ------------------------------------------------------------------

    def _default_model_name(self) -> str:
        """Return the settings-configured default model, else the class default."""
        return self._get_setting("default_model", self.default_model)

    def _ensure_client(self):
        """Lazily initialize and cache the async client."""
        if self._client is None:
            self._client = self._create_client()
        return self._client

    async def _request_client(self):
        """The client for this call: the signed-in token's when there is one, else the API-key client (#19241).

        Signed-in clients are copies of one base client (``with_options``), so they
        share its connection pool instead of opening one per call.
        """
        token = await self._signed_in_token()
        if not token:
            return self._ensure_client()
        if self._oauth_client is None:
            self._oauth_client = self._create_client_for_key(token)
        return self._oauth_client.with_options(api_key=token)

    def _build_params(self, request: LLMRequest, model: str) -> Dict[str, Any]:
        """Build the chat-completions payload from an LLMRequest."""
        params: Dict[str, Any] = {
            "model": model,
            "messages": request.messages,
        }
        if self._accepts_temperature(model):
            params["temperature"] = request.temperature
        if self.include_top_p:
            params["top_p"] = UNSET_TOP_P if request.top_p is None else request.top_p
        max_tokens = request.max_tokens or self.default_max_tokens
        if max_tokens:
            params[self._max_tokens_param(model)] = max_tokens
        if request.stop:
            params["stop"] = request.stop
        if request.tools:
            params["tools"] = openai_function_tool_schemas(request.tools)
            if request.tool_choice:
                params["tool_choice"] = request.tool_choice
        if self.forward_penalty_params:
            api_kwargs: Dict[str, Any] = request.metadata.get("api_kwargs") or {}
            for key in ("presence_penalty", "frequency_penalty"):
                if key in api_kwargs:
                    params[key] = api_kwargs[key]
        # #17305: structured_output used to die here -- the flag reached the
        # payload builder and nothing read it. `response_format` is set before
        # `_extra_params` so a provider-specific override still wins.
        response_format = self._response_format(request)
        if response_format:
            params["response_format"] = response_format
        extra = self._extra_params(request)
        if extra:
            params.update(extra)
        if self.sort_params_for_cache:
            params = sorted_for_cache(params)
        return params

    def _accepts_temperature(self, model: str) -> bool:
        """Whether *model* takes a ``temperature`` field (always, here)."""
        return True

    def _max_tokens_param(self, model: str) -> str:
        """Name of the output-token-limit field for *model* (``max_tokens`` here)."""
        return "max_tokens"

    def _response_format(self, request: LLMRequest) -> Dict[str, Any] | None:
        """Return the ``response_format`` payload for *request*, or None (#17305).

        Clamped to this provider's declared mode, so a subclass speaking
        only bare JSON never receives a ``json_schema`` payload it would
        reject (``note_structured_output`` records what was applied).
        """
        return response_format_for_mode(request, self.structured_output_mode)

    @staticmethod
    def _parse_tool_calls(message: Any) -> List[ToolCall]:
        """Parse SDK tool calls, falling back to ``{}`` on malformed JSON args."""
        calls: List[ToolCall] = []
        if not getattr(message, "tool_calls", None):
            return calls
        for tc in message.tool_calls:
            try:
                args = json.loads(tc.function.arguments) if tc.function.arguments else {}
            except Exception:
                args = {}
            calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))
        return calls

    def _build_response(
        self,
        request: LLMRequest,
        response: Any,
        params: Dict[str, Any],
        start: float,
    ) -> LLMResponse:
        """Map an SDK chat-completions response onto the shared LLMResponse."""
        choice = response.choices[0]
        usage = response.usage
        api_model = response.model or params["model"]
        total_tokens = usage.total_tokens if usage else 0
        tool_calls = self._parse_tool_calls(choice.message)
        # #10582: reasoning/thinking text surfaced by o1/o3, DeepSeek-R1, QwQ,
        # SGLang, and similar OpenAI-compat servers.
        reasoning_content: str | None = getattr(choice.message, "reasoning_content", None) or None
        return LLMResponse(
            content=choice.message.content or "",
            model=api_model,
            provider=self.provider_name,
            processing_time=time.time() - start,
            request_id=request.request_id,
            finish_reason=choice.finish_reason,
            usage={
                "prompt_tokens": usage.prompt_tokens if usage else 0,
                "completion_tokens": usage.completion_tokens if usage else 0,
                "total_tokens": total_tokens,
            },
            tool_calls=tool_calls or None,
            provider_metadata=self._build_provider_metadata(
                model_api_name=api_model,
                api_kwargs_applied=params,
                total_tokens=total_tokens,
            ),
            reasoning_content=reasoning_content,
        )

    async def _chat_completion_impl(self, request: LLMRequest) -> LLMResponse:
        """Execute a non-streaming chat completion.

        Must not raise — errors are returned via ``LLMResponse.error`` so the
        registry can fall back; circuit-breaker accounting happens in
        ``BaseProvider._guarded_completion`` (GH#11488).
        """
        self._total_requests += 1
        start = time.time()
        model = request.model_name or self._default_model_name()
        client = None
        try:
            client = acquire_client(self, await self._request_client())
            params = self._build_params(request, model)
            response = await client.chat.completions.create(**params)
            return self._build_response(request, response, params, start)
        except Exception as exc:
            self._total_errors += 1
            logger.error("%s chat_completion error: %s", self.provider_name, exc)
            return LLMResponse(
                content="",
                model=model,
                provider=self.provider_name,
                processing_time=time.time() - start,
                request_id=request.request_id,
                error=str(exc),
            )
        finally:
            release_client(self, client)

    async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        """Stream a chat completion, yielding text chunks as they arrive."""
        self._total_requests += 1
        model = request.model_name or self._default_model_name()
        client = None
        try:
            client = acquire_client(self, await self._request_client())
            params = self._build_params(request, model)
            params["stream"] = True
            stream = await client.chat.completions.create(**params)
            async for chunk in stream:
                delta = chunk.choices[0].delta.content
                if delta:
                    yield delta
        except Exception as exc:
            self._total_errors += 1
            logger.error("%s stream_completion error: %s", self.provider_name, exc)
            raise
        finally:
            release_client(self, client)  # after the last chunk, on failure, and when the consumer cancels

    async def is_available(self) -> bool:
        """Return True if credentials resolve and the models endpoint responds."""
        client = None
        try:
            client = acquire_client(self, self._ensure_client())
            await client.models.list()
            return True
        except Exception:
            return False
        finally:
            release_client(self, client)

    async def list_models(self) -> List[str]:
        """Return live models, falling back to the provider's static list."""
        client = None
        try:
            await assert_provider_call_allowed(self)
            client = acquire_client(self, self._ensure_client())
            model_list = await client.models.list()
            models = [m.id for m in (model_list.data or [])]
            return models or self._fallback_model_list()
        except Exception:
            return self._fallback_model_list()
        finally:
            release_client(self, client)


__all__ = ["OpenAICompatibleProvider"]
