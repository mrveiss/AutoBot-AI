# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The L1/L2 response-cache methods of ``LLMService``, split out of ``llm_service.py`` (#10597, #3858, #23428).

``LLMService`` inherits them; they read ``self._response_cache``. One rule says whether a request may be cached
(``_is_cacheable``), and one builds its key from the request as the resolved provider will send it (#23828). Every
``LLMRequest`` field is listed below as keyed, uncacheable or without effect on the reply.
"""

from __future__ import annotations

import re
import time
from typing import Any, Awaitable, Callable, Dict, List

from autobot_shared.content_digest import content_digest
from autobot_shared.logging_manager import get_logger
from autobot_shared.message_content import image_count
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import CategoryDefaults
from llm_shared.cache import CachedResponse
from llm_shared.models import (
    INCOMPLETE_FINISH_REASON,
    THINK_OFF_IF_CAPABLE,
    UNKNOWN_FINISH_REASON,
    LLMRequest,
    LLMResponse,
)
from llm_shared.run_credentials import AnsweringCredential, watch_answering_credential
from llm_shared.structured_output import SCHEMA_NAME_KEY

logger = get_logger(__name__)

#: The "Time: HH:MM:SS" line of the per-second dynamic prompt block
#: (``resources/prompts/default/agent.system.dynamic_context.md``).
_LIVE_CLOCK = re.compile(r"\btime:\s*\d{1,2}:\d{2}:\d{2}\b", re.IGNORECASE)

#: ``LLMRequest`` fields that are ``generate_cache_key`` arguments of their own.
_KEY_ARGUMENT_FIELDS = ("messages", "model_name", "temperature", "top_p", "max_tokens", "structured_output")
#: Fields keyed together as the ``options`` argument. ``llm_type`` is here because the Anthropic adapter rewrites the
#: payload by it before sending.
_KEY_OPTION_FIELDS = (
    "max_tokens_explicit",
    "frequency_penalty",
    "presence_penalty",
    "stop",
    "json_schema",
    "llm_type",
)
#: Keyed in another form: ``provider`` as the resolved provider's name, ``metadata`` as ``_KEYED_METADATA``.
_KEY_DERIVED_FIELDS = ("provider", "metadata")
#: ``_is_cacheable`` refuses a request that sets one of these.
_UNCACHEABLE_FIELDS = ("stream", "tools", "tool_choice")
#: Fields that do not change the reply: labels, delivery and scheduling.
_NO_EFFECT_FIELDS = (
    "timeout",
    "retry_count",
    "fallback_enabled",
    "request_id",
    "lightweight_mode",
    "priority",
    "usage_sink",
)
#: ``metadata`` entries a provider reads into what it sends (``api_kwargs`` makes a request uncacheable instead).
_KEYED_METADATA = ("num_ctx", "num_gpu", "think", THINK_OFF_IF_CAPABLE, "chat_template", SCHEMA_NAME_KEY)


def _holds_live_clock(messages: List[Dict[str, str]]) -> bool:
    """Whether a system prompt carries the time to the second: its reply may depend on it, and its key never recurs."""
    system = (m for m in messages if m.get("role") == CategoryDefaults.ROLE_SYSTEM)
    return any(_LIVE_CLOCK.search(str(m.get("content", ""))) for m in system)


def _keyed_options(request: LLMRequest) -> Dict[str, Any]:
    """Everything besides ``generate_cache_key``'s own arguments that changes what is sent."""
    options: Dict[str, Any] = {name: getattr(request, name) for name in _KEY_OPTION_FIELDS}
    options["metadata"] = {name: request.metadata[name] for name in _KEYED_METADATA if name in request.metadata}
    options["message_extras"] = [
        {name: value for name, value in message.items() if name not in ("role", "content")}
        for message in request.messages
    ]
    return options


def _as_sent(provider: Any, request: LLMRequest) -> LLMRequest:
    """*request* with the values *provider* will really send, where the provider states that they differ (#23499)."""
    rewrite = getattr(type(provider), "request_as_sent", None)
    return request if rewrite is None else rewrite(request)


def _answering(request: LLMRequest, provider: Any) -> tuple[str, str] | None:
    """What *provider* says answers *request*, as ``(model, endpoint)``; None when it does not say (#23834)."""
    ask = getattr(provider, "answers_with", None)
    answer = ask(request) if callable(ask) else None
    return answer if isinstance(answer, tuple) else None


async def _credential_source(provider: Any) -> str | None:
    """Whose credential *provider* says this call runs on; None when its reply must not be shared (#23876)."""
    ask = getattr(type(provider), "credential_source", None)
    return "" if ask is None else await ask(provider)


def _answered_on(provider: Any, sent: AnsweringCredential) -> str | None:
    """Whose credential the send says it used (#23876); None when it does not say and a sign-in is possible."""
    from llm_shared.provider_oauth_credentials import sign_in_configured  # noqa: PLC0415  # lazy: DB stack

    source = sent.sources.get(provider.provider_name)
    if source is None and not sign_in_configured(provider.provider_name):
        return ""  # nothing to choose from: the API key, or no credential at all
    return source


class LLMResponseCacheMixin:
    """Cache lookup, store and hit-rate helpers shared by ``chat()`` and the optimized vLLM path."""

    _response_cache: object

    async def _check_response_cache(
        self,
        request: LLMRequest,
        resolve_provider: Callable[[], Awaitable[tuple[Any, str | None]]],
        use_cache: bool,
        start_time: float,
    ) -> tuple[LLMResponse | None, tuple | None]:
        """``chat()``'s cache lookup (#10597): ``(cached_response_or_None, slot_or_None)``.

        The provider is resolved first, with the conversation's pin applied, so the key names the one that would
        answer (#23828). An uncacheable request resolves nothing.
        """
        if not self._is_cacheable(request, request.temperature, use_cache):
            return None, None
        provider, _ = await resolve_provider()
        return await self._lookup_response(request, provider, start_time)

    async def _optimized_lookup(self, request: LLMRequest, provider: Any, start_time: float) -> tuple:
        """``chat_optimized``'s cache lookup, under the same rule and key as ``chat()``.

        The shipped dynamic prompt block holds the time to the second, so only a prompt built from a template
        without it is cached (#23829).
        """
        if not self._is_cacheable(request, request.temperature, True):
            return None, None
        return await self._lookup_response(request, provider, start_time)

    def _is_cacheable(self, request: LLMRequest, temperature: float, use_cache: bool) -> bool:
        """The one rule, for ``chat()`` and ``chat_optimized``: may this request be read from / stored in the cache?

        Only near-deterministic, safely-reusable requests qualify: caching must
        be enabled, the response cache present, and the request must not stream,
        use tools, request extended thinking, run at a temperature above the
        configured determinism threshold, carry an image (private, and its answer
        is about that one picture), or carry a system prompt with the time
        to the second (#23829). Forced structured output IS cacheable
        (#10665) — it's deterministic JSON and is part of the cache key, so a
        structured request never reuses a free-text response.
        """
        if not (use_cache and config.llm_response_cache and self._response_cache is not None):
            return False
        if request.stream:
            return False
        if getattr(request, "tools", None) or getattr(request, "tool_choice", None):
            return False
        if request.metadata.get("api_kwargs"):  # extended-thinking / provider-specific knobs
            return False
        if image_count(request.messages) or _holds_live_clock(request.messages):
            return False
        return temperature is not None and temperature <= config.llm_cache_max_temperature

    def _response_key(self, request: LLMRequest, provider: Any, source: str = "") -> str | None:
        """The key of *request* as *provider* will send it, None when the provider cannot say what answers it.

        It holds the model that answers and a digest of the endpoint, so another default model or another endpoint
        under the same provider name is another key (#23834). *source* is whose credential answers, when it is not
        the shared one: two organisations' sign-ins are two keys (#23876).

        An unset ``top_p`` keys as ``None``, distinct from any explicit value, unless the provider states what it
        sends instead (vLLM, #23499): providers resolve an unset value differently (the OpenAI-compatible wire sends
        1.0, Ollama its setting), so equating it with ``config.llm_top_p`` could reuse a reply sampled differently
        (#23428).
        """
        sent = _as_sent(provider, request)
        answer = _answering(sent, provider)
        if answer is None:
            return None
        model, endpoint = answer
        options = {**_keyed_options(sent), "endpoint": content_digest(endpoint)}
        if source:  # absent without a sign-in, so those keys do not change
            options["credential"] = source
        return self._response_cache.generate_cache_key(
            messages=sent.messages,
            model=model,
            temperature=sent.temperature,
            top_p=sent.top_p,
            max_tokens=sent.max_tokens,
            structured_output=sent.structured_output,
            provider=provider.provider_name,
            options=options,
        )

    async def _lookup_response(self, request: LLMRequest, provider: Any, start_time: float) -> tuple:
        """``(LLMResponse, slot)`` on a hit, ``(None, slot)`` on a miss, ``(None, None)`` when nothing may be shared.

        The slot is ``(key, provider name, model name, answer, credential source, send record)``: where a reply may
        be stored, whose reply it must be, and where the send notes the credential it really used.
        """
        source = None if provider is None else await _credential_source(provider)
        if source is None:
            return None, None
        cache_key = self._response_key(request, provider, source)
        if cache_key is None:
            return None, None
        answer, sent = _answering(request, provider), watch_answering_credential()
        slot = (cache_key, provider.provider_name, request.model_name, answer, source, sent)
        cached = await self._response_cache.get(cache_key)
        if cached is None:
            return None, slot
        logger.debug("Cache hit for request %s", request.request_id[:8])
        response = LLMResponse(
            content=cached.content,
            model=cached.model,
            provider=provider.provider_name,
            processing_time=time.time() - start_time,
            request_id=request.request_id,
            cached=True,
            metadata=cached.metadata or {},
            finish_reason=cached.finish_reason or UNKNOWN_FINISH_REASON,
        )
        self._calculate_cache_hit_rate(response)
        return response, slot

    async def _store_response(
        self, slot: tuple | None, request: LLMRequest, provider: Any, response: LLMResponse
    ) -> None:
        """Store a successful reply, only when what answered is what *slot* was made for (#23828).

        A reply from a fallback model or provider is not stored, so it is never served for the original one. Nor is
        one the send made on another credential than the lookup found, or did not account for (#23876).
        """
        if not slot or response.error or response.fallback_used or not response.content:
            return
        if response.finish_reason == INCOMPLETE_FINISH_REASON:  # stopped early: never served again (#24603)
            return
        cache_key, *keyed_for, sent = slot
        answered_by = [provider.provider_name, request.model_name, _answering(request, provider)]
        if [*answered_by, _answered_on(provider, sent)] != keyed_for:
            return
        await self._response_cache.set(
            cache_key,
            CachedResponse(
                content=response.content,
                model=response.model,
                tokens_used=response.tokens_used,
                processing_time=response.processing_time,
                metadata={"request_id": request.request_id},
                finish_reason=response.finish_reason,
            ),
        )

    def _calculate_cache_hit_rate(self, response: LLMResponse) -> None:
        """Attach vLLM prefix-cache hit rate to response metadata.

        Mirrors ``LLMInterface._calculate_cache_hit_rate`` (interface.py
        line 1372).  No-ops when the response has no cached_tokens in usage.
        """
        if not response.usage or "cached_tokens" not in response.usage:
            return
        cached_tokens = response.usage.get("cached_tokens", 0)
        total_tokens = response.usage.get("prompt_tokens", 0)
        hit_rate = (cached_tokens / total_tokens * 100) if total_tokens > 0 else 0.0
        response.metadata["cache_hit_rate"] = hit_rate
