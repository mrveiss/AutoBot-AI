# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Mistral provider for the multi-provider LLM layer (#10549).

Mistral (Le Chat / Codestral / Devstral) exposes an OpenAI-compatible Chat
Completions API at ``https://api.mistral.ai/v1`` so this implementation
delegates to the ``openai`` SDK pointed at that base URL — mirroring the
sibling Groq / OpenRouter providers rather than inventing a new pattern.
The ``openai`` package is imported lazily so the application boots normally
when it is absent.

API key is read (in priority order) from:
  1. ``settings["api_key"]``
  2. Environment variable ``MISTRAL_API_KEY`` (via ssot_config)

API keys are never logged. The provider is credential-gated: with no key it
reports ``is_available() is False`` instead of crashing.
"""

from __future__ import annotations

import json as _json
import time
from typing import Any, AsyncIterator, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.ssot_hosted_models import hosted_default_model
from constants.model_constants import (
    MISTRAL_CODESTRAL_LATEST,
    MISTRAL_DEVSTRAL_LATEST,
    MISTRAL_LARGE_LATEST,
    MISTRAL_MEDIUM_LATEST,
    MISTRAL_NEMO,
    MISTRAL_SMALL_LATEST,
)
from llm_shared.models import LLMRequest, LLMResponse, ToolCall
from llm_shared.run_scoped_client import without_server_extras
from llm_shared.structured_output import StructuredOutputMode, response_format_for_mode
from llm_shared.types import ProviderType
from services.provider_key_vault import resolve_provider_key
from services.vault_bound_key import resolve_llm_api_key

from ..base_provider import BaseProvider
from ..provider_egress import assert_provider_call_allowed
from .message_formatting import openai_function_tool_schemas
from .rotating_client import acquire_client, release_client, retire_client

logger = get_logger(__name__)

MISTRAL_API_BASE_URL = "https://api.mistral.ai/v1"

MISTRAL_MODELS: List[str] = [
    MISTRAL_LARGE_LATEST,
    MISTRAL_MEDIUM_LATEST,
    MISTRAL_SMALL_LATEST,
    MISTRAL_CODESTRAL_LATEST,
    MISTRAL_DEVSTRAL_LATEST,
    MISTRAL_NEMO,
]

_DEFAULT_MODEL = hosted_default_model("mistral")  # #15501


class MistralProvider(BaseProvider):
    """
    Mistral LLM provider implementation.

    Supports chat completion, streaming, and tool/function calling for the
    Mistral model family (mistral-large/-medium/-small, Codestral for code,
    Devstral, Nemo) via Mistral's OpenAI-compatible API.
    Requires the ``openai`` package (``pip install openai``).
    """

    provider_name = ProviderType.MISTRAL.value
    #: #17305: the endpoint honours `response_format: {"type": "json_object"}`.
    #: Schema mode is not claimed here -- see `_build_params`.
    structured_output_mode = StructuredOutputMode.JSON_OBJECT

    def __init__(self, settings: Dict[str, Any] | None = None) -> None:
        super().__init__(settings)
        self._client_key: str | None = None
        self._base_url: str | None = None
        self._client = None

    def _resolve_api_key(self) -> str | None:
        """Explicit ``api_key`` first, else the vault resolved on every call so a rotation applies (#22628)."""
        return resolve_llm_api_key(
            self.settings, lambda: resolve_provider_key("MISTRAL_API_KEY", config.mistral_api_key)
        )

    def _resolve_base_url(self) -> str:
        """Resolve base URL, defaulting to the public Mistral endpoint."""
        if self._base_url:
            return self._base_url
        self._base_url = self._get_setting("base_url") or config.mistral_api_base_url or MISTRAL_API_BASE_URL
        return self._base_url

    def _ensure_client(self):
        """Lazily initialize the async OpenAI client aimed at Mistral."""
        api_key = self._resolve_api_key()
        if self._client is not None and self._client_key in (None, api_key):  # a rotated key rebuilds it (#22628)
            return self._client
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:
            raise ImportError("openai package not installed. Run: pip install openai") from exc
        if not api_key:
            raise ValueError(
                "Mistral API key not configured. Set MISTRAL_API_KEY or provide api_key in provider settings."
            )
        client = AsyncOpenAI(api_key=api_key, base_url=self._resolve_base_url())
        new_client = without_server_extras(client, self.settings)  # built first (see anthropic)
        old_client, self._client, self._client_key = self._client, new_client, api_key
        retire_client(self, old_client)
        return new_client

    def _build_params(self, request: LLMRequest, model: str, *, stream: bool) -> Dict[str, Any]:
        """Assemble the kwargs sent to the OpenAI-compatible chat endpoint."""
        params: Dict[str, Any] = {
            "model": model,
            "messages": request.messages,
            "temperature": request.temperature,
        }
        if stream:
            params["stream"] = True
        if request.max_tokens:
            params["max_tokens"] = request.max_tokens
        if request.stop:
            params["stop"] = request.stop
        # #17305: Mistral's chat endpoint takes the OpenAI `response_format`.
        # Declared as json_object rather than json_schema: bare JSON mode is
        # what this repo can assert for the pinned API, and a schema is
        # dropped visibly (applied mode) instead of being sent on a guess.
        response_format = response_format_for_mode(request, self.structured_output_mode)
        if response_format:
            params["response_format"] = response_format
        if not stream and request.tools:
            params["tools"] = openai_function_tool_schemas(request.tools)
            if request.tool_choice:
                params["tool_choice"] = request.tool_choice
        return params

    @staticmethod
    def _parse_tool_calls(choice) -> List[ToolCall]:
        """Convert OpenAI-style tool_calls into shared ToolCall objects."""
        tool_calls: List[ToolCall] = []
        for tc in choice.message.tool_calls or []:
            try:
                args = _json.loads(tc.function.arguments) if tc.function.arguments else {}
            except Exception:
                args = {}
            tool_calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))
        return tool_calls

    async def _chat_completion_impl(self, request: LLMRequest) -> LLMResponse:
        """Execute a non-streaming chat completion via Mistral."""
        self._total_requests += 1
        start = time.time()
        model = request.model_name or self._get_setting("default_model", _DEFAULT_MODEL)
        client = None
        try:
            client = acquire_client(self, self._ensure_client())
            params = self._build_params(request, model, stream=False)
            response = await client.chat.completions.create(**params)
            return self._build_response(request, response, params, start)
        except Exception as exc:
            self._total_errors += 1
            logger.error("Mistral chat_completion error: %s", exc)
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

    def _build_response(self, request: LLMRequest, response, params: Dict[str, Any], start: float) -> LLMResponse:
        """Map a successful API response onto the shared LLMResponse."""
        choice = response.choices[0]
        usage = {
            "prompt_tokens": response.usage.prompt_tokens,
            "completion_tokens": response.usage.completion_tokens,
            "total_tokens": response.usage.total_tokens,
        }
        tool_calls = self._parse_tool_calls(choice)
        return LLMResponse(
            content=choice.message.content or "",
            model=response.model,
            provider=self.provider_name,
            processing_time=time.time() - start,
            request_id=request.request_id,
            finish_reason=choice.finish_reason,
            usage=usage,
            tool_calls=tool_calls or None,
            provider_metadata=self._build_provider_metadata(
                model_api_name=response.model,
                api_kwargs_applied=params,
                total_tokens=usage["total_tokens"],
            ),
        )

    async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        """Stream a chat completion from Mistral, yielding text chunks."""
        self._total_requests += 1
        model = request.model_name or self._get_setting("default_model", _DEFAULT_MODEL)
        client = None
        try:
            client = acquire_client(self, self._ensure_client())
            params = self._build_params(request, model, stream=True)
            stream = await client.chat.completions.create(**params)
            async for chunk in stream:
                delta = chunk.choices[0].delta.content
                if delta:
                    yield delta
        except Exception as exc:
            self._total_errors += 1
            logger.error("Mistral stream_completion error: %s", exc)
            raise
        finally:
            release_client(self, client)  # after the last chunk, on failure, and when the consumer cancels

    async def is_available(self) -> bool:
        """Return True if the API key is set and the models endpoint responds."""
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
        """Return available Mistral models, falling back to the static list."""
        client = None
        try:
            await assert_provider_call_allowed(self)
            client = acquire_client(self, self._ensure_client())
            model_list = await client.models.list()
            return [m.id for m in model_list.data]
        except Exception:
            return list(MISTRAL_MODELS)
        finally:
            release_client(self, client)


__all__ = ["MistralProvider", "MISTRAL_MODELS", "MISTRAL_API_BASE_URL"]
