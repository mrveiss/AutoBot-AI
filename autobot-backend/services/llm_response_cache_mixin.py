# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The L1/L2 response-cache methods of ``LLMService``, split out of ``llm_service.py`` (#10597, #3858, #23428).

``LLMService`` inherits them; they read ``self._response_cache``. The cache key carries every sampling field that
changes the reply, ``top_p`` included, so two requests that differ only in ``top_p`` never share an entry. It also
carries the requested provider and the ``json_schema`` (#23584).
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import CategoryDefaults, LLMDefaults
from llm_shared.cache import CachedResponse
from llm_shared.models import LLMRequest, LLMResponse

logger = get_logger(__name__)

#: The "Time: HH:MM:SS" line of the per-second dynamic prompt block
#: (``resources/prompts/default/agent.system.dynamic_context.md``).
_LIVE_CLOCK = re.compile(r"\bTime:\s*\d{1,2}:\d{2}:\d{2}\b")


def _holds_live_clock(messages: List[Dict[str, str]]) -> bool:
    """Whether a system prompt carries the time to the second: its reply may depend on it, and its key never recurs."""
    system = (m for m in messages if m.get("role") == CategoryDefaults.ROLE_SYSTEM)
    return any(_LIVE_CLOCK.search(str(m.get("content", ""))) for m in system)


class LLMResponseCacheMixin:
    """Cache lookup, store and hit-rate helpers shared by ``chat()`` and the optimized vLLM path."""

    _response_cache: object

    async def _check_response_cache(
        self,
        request: LLMRequest,
        messages: List[Dict[str, str]],
        selected_model: str | None,
        provider_name: str | None,
        temp: float,
        tokens: int | None,
        use_cache: bool,
        start_time: float,
    ) -> tuple[LLMResponse | None, str | None]:
        """Look up the L1/L2 response cache for chat() (#10597, extracted for
        function-length compliance — #16526/#620). Returns
        ``(cached_response_or_None, cache_key_or_None)``.
        """
        if not self._is_cacheable(request, temp, use_cache):
            return None, None
        cached, cache_key = await self._optimized_check_cache(
            messages,
            selected_model or "",
            provider_name or "auto",
            request.request_id,
            start_time,
            temperature=temp,
            max_tokens=tokens,
            structured_output=request.structured_output,
            top_p=request.top_p,
            json_schema=request.json_schema,
        )
        if cached is not None:
            self._calculate_cache_hit_rate(cached)
        return cached, cache_key

    def _is_cacheable(self, request: LLMRequest, temperature: float, use_cache: bool) -> bool:
        """The one rule, for ``chat()`` and ``chat_optimized``: may this request be read from / stored in the cache?

        Only near-deterministic, safely-reusable requests qualify: caching must
        be enabled, the response cache present, and the request must not stream,
        use tools, request extended thinking, run at a temperature above the
        configured determinism threshold, or carry a system prompt with the time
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
        if _holds_live_clock(request.messages):
            return False
        return temperature is not None and temperature <= config.llm_cache_max_temperature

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

    async def _optimized_check_cache(
        self,
        messages: List[Dict[str, str]],
        model_name: str,
        provider: str,
        request_id: str,
        start_time: float,
        temperature: float = LLMDefaults.DEFAULT_TEMPERATURE,
        max_tokens: int | None = None,
        structured_output: bool = False,
        top_p: float | None = None,
        json_schema: Dict[str, Any] | None = None,
    ) -> tuple:
        """Look up L1/L2 cache for a chat request.

        Mirrors the cache-check block in ``LLMInterface._check_cache``
        (interface.py line 765).  Shared by ``chat()`` (#10597) and the
        optimized vLLM path; ``provider``, ``temperature``, ``max_tokens``,
        ``top_p``, ``structured_output`` and ``json_schema`` are part of the cache key so calls differing only
        in those don't collide. An unset ``top_p`` keys as ``None``, distinct from any explicit value:
        providers resolve an unset value differently (the OpenAI-compatible wire sends 1.0, Ollama the
        setting), so equating it with ``config.llm_top_p`` could reuse a reply sampled differently (#23428).

        Returns:
            ``(LLMResponse, cache_key)`` on hit; ``(None, cache_key)`` on miss.
        """
        cache_key = self._response_cache.generate_cache_key(
            messages=messages,
            model=model_name,
            temperature=temperature,
            top_p=top_p,
            max_tokens=max_tokens,
            structured_output=structured_output,
            provider=provider,
            json_schema=json_schema,
        )
        cached = await self._response_cache.get(cache_key)
        if cached is not None:
            processing_time = time.time() - start_time
            logger.debug("Cache hit for optimized request %s", request_id[:8])
            return (
                LLMResponse(
                    content=cached.content,
                    model=cached.model,
                    provider=provider,
                    processing_time=processing_time,
                    request_id=request_id,
                    cached=True,
                    metadata=cached.metadata or {},
                ),
                cache_key,
            )
        return None, cache_key

    async def _optimized_lookup(self, request: LLMRequest, messages: List[Dict[str, str]], start_time: float) -> tuple:
        """``chat_optimized``'s cache lookup, keyed like ``chat()``.

        The key carries the temperature inference will use (#23502, not a fixed 0.7), ``max_tokens``,
        ``structured_output`` and ``json_schema``, so requests differing only in those never share a reply.

        A request ``_is_cacheable`` refuses is neither read nor stored: ``(None, None)``. Otherwise
        ``(LLMResponse, key)`` on a hit and ``(None, key)`` on a miss. The shipped dynamic prompt block holds the
        time to the second, so only a prompt built from a template without it is cached (#23829).
        """
        if not self._is_cacheable(request, request.temperature, True):
            return None, None
        return await self._optimized_check_cache(
            messages,
            request.model_name,
            "vllm",
            request.request_id,
            start_time,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
            structured_output=request.structured_output,
            top_p=request.top_p,
            json_schema=request.json_schema,
        )

    async def _optimized_store_cache(self, cache_key: str, response: LLMResponse, request_id: str) -> None:
        """Store a successful optimized-chat response in the L1/L2 cache."""
        await self._response_cache.set(
            cache_key,
            CachedResponse(
                content=response.content,
                model=response.model,
                tokens_used=response.tokens_used,
                processing_time=response.processing_time,
                metadata={"request_id": request_id},
            ),
        )
