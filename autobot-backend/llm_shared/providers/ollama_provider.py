# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Ollama provider for the multi-provider LLM layer (#1806).

Registry-facing BaseProvider implementation that delegates chat_completion
to ``llm_shared.providers.ollama.OllamaRequestExecutor`` (which carries
OpenTelemetry tracing and circuit breaker protection) and streams through the
same executor (``stream_text``): one ``/api/chat`` payload builder for both (#23416).

The base URL is read (in priority order) from:
  1. ``settings["base_url"]``
  2. SSOT config (``autobot_shared.ssot_config.get_ollama_url()``)
  3. Environment variable ``AUTOBOT_OLLAMA_ENDPOINT``
  4. Hard default: ``http://127.0.0.1:11434``

Moved from llm_providers/ as part of Phase 2 consolidation (MVA-178 / GH#7637).
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any, AsyncIterator, Dict, List

import aiohttp

from autobot_shared.http_client import get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.ollama_urls import ollama_generate_url, ollama_tags_url
from autobot_shared.ssot_config import config as _ssot_config
from autobot_shared.ssot_config import get_ollama_url
from llm_shared.models import THINK_OFF_IF_CAPABLE, LLMRequest, LLMResponse
from llm_shared.structured_output import StructuredOutputMode
from llm_shared.types import ProviderType

from ..base_provider import BaseProvider
from ..provider_egress import assert_provider_call_allowed
from ..vision_capability import resolve_model_supports_vision
from .chat_template_loader import render_chat_template

logger = get_logger(__name__)


async def _templated_text(resp: aiohttp.ClientResponse) -> AsyncIterator[str]:
    """The text of a ``/api/generate`` stream; an error chunk raises, after the text already yielded (#24603)."""
    from utils.async_stream_processor import PARTIAL_ANSWER_ERROR  # noqa: PLC0415  # lazy, as in ollama.py

    yielded = False
    async for line in resp.content:
        decoded = line.decode("utf-8").strip()
        if not decoded:
            continue
        chunk = json.loads(decoded)
        if error := chunk.get("error"):
            raise RuntimeError(f"{PARTIAL_ANSWER_ERROR if yielded else 'Ollama stream error'}: {error}")
        if text := chunk.get("message", {}).get("content", "") or chunk.get("response", ""):
            yielded = True
            yield text
        if chunk.get("done"):
            break


class OllamaProvider(BaseProvider):
    """
    Ollama provider implementation conforming to BaseProvider.

    Delegates to the existing llm_shared OllamaRequestExecutor (the inner one
    at providers/ollama.py) for actual inference and streaming while exposing
    the uniform BaseProvider interface required by the ProviderRegistry.
    """

    provider_name = ProviderType.OLLAMA.value
    # #17305: the delegate sends `format: "json"` (providers/ollama.py), so this
    # provider honours `structured_output` on the wire -- it was the only one
    # that did before #17305. Declaring the inherited NONE here would have made
    # `note_structured_output` log "not honoured natively by provider=ollama" on
    # every structured Ollama call and record `structured_output_mode_applied:
    # none`, both false: the inverse of the AC4 gap this PR exists to surface.
    structured_output_mode = StructuredOutputMode.JSON_OBJECT
    image_input = True  # a message's ``images`` list: providers/ollama.py

    async def reads_images(self, request: LLMRequest) -> bool:
        """The runtime's own answer for the model; never for a ``chat_template`` request, which is sent as text."""
        if request.metadata.get("chat_template"):
            return False
        return await resolve_model_supports_vision(self._model_for(request), self._resolve_base_url())

    def __init__(self, settings: Dict[str, Any] | None = None) -> None:
        super().__init__(settings)
        self._base_url: str | None = None
        self._delegate = None

    def applied_structured_output_mode(self, request: LLMRequest) -> StructuredOutputMode:
        """Report what this request actually gets, not what the provider can do (#17305).

        Two paths drop `format` even though the provider supports it, and a
        capability flag that ignored them would be the same lie in the other
        direction:

        - a request carrying ``metadata["chat_template"]`` is rendered and POSTed
          to ``/api/generate`` by ``_chat_completion_impl`` below, a payload with
          no ``format`` field at all (#4525);
        - ``providers/ollama.py`` suppresses ``format: "json"`` when tools will be
          sent, because Ollama rejects the combination (#7911). That predicate is
          imported rather than re-approximated -- two copies of "will tools be
          sent" is how the two answers drift apart.
        """
        from llm_shared.providers.ollama import _model_supports_tools  # noqa: PLC0415

        if request.metadata.get("chat_template"):
            return StructuredOutputMode.NONE
        model = self._model_for(request)
        if request.tools and _model_supports_tools(model):
            return StructuredOutputMode.NONE
        return super().applied_structured_output_mode(request)

    def _model_for(self, request: LLMRequest) -> str:
        """The model an Ollama request runs on: one answer for chat, stream and template paths (#23502).

        The request's own model wins, then this provider's ``default_model`` setting, then the executor's
        configured default (``LLMSettings.default_model``), the one the chat path always fell back to.
        """
        return (
            request.model_name
            or self._get_setting("default_model", "")
            or self._ensure_delegate().settings.default_model
        )

    def model_sent_for(self, request: LLMRequest) -> str:
        """``_model_for``: the executor's configured default is this provider's last resort (#23834)."""
        return self._model_for(request)

    def _resolve_base_url(self) -> str:
        """Resolve the Ollama base URL from settings, SSOT config, or env."""
        if self._base_url:
            return self._base_url
        self._base_url = self._get_setting("base_url") or get_ollama_url()
        return self._base_url

    def resolved_base_url(self) -> str:
        """The Ollama base URL this provider talks to (settings, else the SSOT endpoint)."""
        return self._resolve_base_url()

    def _ensure_delegate(self):
        """Lazily construct the llm_shared OllamaRequestExecutor delegate."""
        if self._delegate is not None:
            return self._delegate
        from llm_shared.models import LLMSettings
        from llm_shared.providers.ollama import OllamaRequestExecutor
        from llm_shared.streaming import StreamingManager

        settings = LLMSettings()
        streaming_manager = StreamingManager()
        self._delegate = OllamaRequestExecutor(
            settings=settings,
            streaming_manager=streaming_manager,
        )
        self._delegate.ollama_host = self._resolve_base_url()
        return self._delegate

    async def _chat_completion_impl(self, request: LLMRequest) -> LLMResponse:
        """Delegate to llm_shared OllamaProvider (carries OTel tracing + circuit breaker).

        When ``request.metadata["chat_template"]`` is set the messages are
        rendered via Jinja2 before being forwarded so local models receive a
        properly formatted prompt regardless of their native template support.
        """
        self._total_requests += 1
        try:
            chat_template = request.metadata.get("chat_template")
            if chat_template:
                return await self._chat_completion_templated(request, chat_template)

            delegate = self._ensure_delegate()
            delegate.ollama_host = self._resolve_base_url()
            routed = dataclasses.replace(request, model_name=self._model_for(request))
            response = await delegate.chat_completion(await self._gate_think(routed))
            if response.error:
                self._total_errors += 1
            else:
                api_kwargs = {
                    "model": response.model,
                    "messages": request.messages,
                    "options": {"temperature": request.temperature},
                }
                response.provider_metadata = self._build_provider_metadata(
                    model_api_name=response.model,
                    api_kwargs_applied=api_kwargs,
                    total_tokens=response.usage.get("total_tokens") if response.usage else None,
                )
            return response
        except Exception as exc:
            self._total_errors += 1
            logger.error("OllamaProvider delegation error: %s", exc)
            return LLMResponse(
                content="",
                model=request.model_name or "",  # not _model_for: the failure may be the delegate itself (#23502)
                provider=self.provider_name,
                processing_time=0.0,
                request_id=request.request_id,
                error=str(exc),
            )

    async def _gate_think(self, request: LLMRequest) -> LLMRequest:
        """*request* with thinking off when it asked for that and THIS model and endpoint support thinking (#23532).

        Decided here because only the provider knows both. The caller's request is not changed: a fallback hop
        decides again for its own model.
        """
        if not request.metadata.get(THINK_OFF_IF_CAPABLE):
            return request
        from chat_workflow.reasoning_kwargs import ollama_think_kwargs  # noqa: PLC0415

        endpoint = ollama_generate_url(self._resolve_base_url())
        think = await ollama_think_kwargs(request.model_name, endpoint, False)
        return dataclasses.replace(request, metadata={**request.metadata, **think})

    async def _chat_completion_templated(self, request: LLMRequest, chat_template: str) -> LLMResponse:
        """Render ``chat_template`` and POST to /api/generate directly (#4525)."""
        # GH#11488: breaker accounting (Issue #6770) now lives at the
        # BaseProvider._guarded_completion seam — wrapping the same
        # "ollama_service" breaker here again double-counted failures.
        base_url = self._resolve_base_url()
        model = self._model_for(request)
        raw_messages = [
            (
                {"role": m["role"], "content": m["content"]}
                if isinstance(m, dict)
                else {"role": m.role, "content": m.content}
            )
            for m in request.messages
        ]
        prompt = render_chat_template(raw_messages, chat_template)
        payload: Dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": request.temperature},
        }
        if request.max_tokens:
            payload["options"]["num_predict"] = request.max_tokens

        async def _generate() -> Dict[str, Any]:
            http_client = get_http_client()
            timeout = aiohttp.ClientTimeout(total=None, connect=_ssot_config.timeout.connect, sock_read=None)
            async with await http_client.post(
                ollama_generate_url(base_url),
                headers={"Content-Type": "application/json"},
                json=payload,
                timeout=timeout,
            ) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    raise RuntimeError(f"Ollama generate returned HTTP {resp.status}: {body}")
                return await resp.json()

        data = await _generate()
        content = data.get("response", "")
        usage = {
            "prompt_tokens": data.get("prompt_eval_count", 0),
            "completion_tokens": data.get("eval_count", 0),
            "total_tokens": data.get("prompt_eval_count", 0) + data.get("eval_count", 0),
        }
        return LLMResponse(
            content=content,
            model=model,
            provider=self.provider_name,
            processing_time=data.get("total_duration", 0) / 1e9,
            request_id=request.request_id,
            usage=usage,
            finish_reason=data.get("done_reason") or "stop",  # "length": cut by num_predict (#24603)
            provider_metadata=self._build_provider_metadata(
                model_api_name=model,
                api_kwargs_applied=payload,
                total_tokens=usage["total_tokens"],
            ),
        )

    async def stream_completion(self, request: LLMRequest) -> AsyncIterator[str]:
        """Stream from Ollama: the executor's one request path for chat, ``/api/generate`` for a chat template."""
        self._total_requests += 1
        model = self._model_for(request)
        if not model:
            raise ValueError("No model specified for Ollama streaming")
        try:
            if request.metadata.get("chat_template"):
                chunks = self._stream_templated(request, model)
            else:
                delegate = self._ensure_delegate()
                delegate.ollama_host = self._resolve_base_url()
                chunks = delegate.stream_text(request, model)
            async for text in chunks:
                yield text
        except Exception as exc:
            self._total_errors += 1
            logger.error("Ollama stream_completion error: %s", exc)
            raise

    async def _stream_templated(self, request: LLMRequest, model: str) -> AsyncIterator[str]:
        """Render ``chat_template`` and stream ``/api/generate`` (#4525); the chat payload is not built here."""
        raw_messages = [
            (
                {"role": m["role"], "content": m["content"]}
                if isinstance(m, dict)
                else {"role": m.role, "content": m.content}
            )
            for m in request.messages
        ]
        payload: Dict[str, Any] = {
            "model": model,
            "prompt": render_chat_template(raw_messages, request.metadata["chat_template"]),
            "stream": True,
            "options": {"temperature": request.temperature},
        }
        if request.max_tokens:
            payload["options"]["num_predict"] = request.max_tokens
        timeout = aiohttp.ClientTimeout(total=None, connect=_ssot_config.timeout.connect, sock_read=None)
        async with await get_http_client().post(
            ollama_generate_url(self._resolve_base_url()),
            headers={"Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Ollama stream returned HTTP {resp.status}: {await resp.text()}")
            async for text in _templated_text(resp):
                yield text

    async def is_available(self) -> bool:
        """Return True if the Ollama /api/tags endpoint responds with HTTP 200."""
        try:
            http_client = get_http_client()
            timeout = aiohttp.ClientTimeout(total=5.0)
            async with await http_client.get(
                ollama_tags_url(self._resolve_base_url()),
                timeout=timeout,
            ) as resp:
                return resp.status == 200
        except Exception:
            return False

    async def list_models(self) -> List[str]:
        """Discover locally available models via the Ollama /api/tags endpoint."""
        try:
            await assert_provider_call_allowed(self)
            http_client = get_http_client()
            timeout = aiohttp.ClientTimeout(total=10.0)
            async with await http_client.get(
                ollama_tags_url(self._resolve_base_url()),
                timeout=timeout,
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return [m["name"] for m in data.get("models", [])]
        except Exception as exc:
            logger.warning("Failed to list Ollama models: %s", exc)
        return []


__all__ = ["OllamaProvider"]
