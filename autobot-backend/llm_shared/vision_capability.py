# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a model can take: whether it reads images, whether it can think (#11538, #21770).

One home for the chat loop and for the provider layer, which refuses a request with an image for a model that
cannot read one (``provider_egress.assert_images_allowed``).

The model runtime's model-details endpoint (``/api/show``) reports a
``capabilities`` list per tag. That is the only authority for an Ollama model:
it is read once per tag and cached for ``CHAT_VISION_CAPABILITY_TTL_S``. A
failed lookup, or an endpoint that reports no capabilities, is no answer: the
model gets no image, the turn goes on, and the lookup is repeated after
``CHAT_VISION_CAPABILITY_FAILURE_TTL_S``. The model-name substrings
(``CHAT_VISION_MODEL_PATTERNS``) are for every other API, hosted or local: those do not say.
"""

from __future__ import annotations

import time

import aiohttp

from autobot_shared.env_utils import env_float, env_int, env_str
from autobot_shared.http_client import get_http_client
from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.logging_manager import get_logger
from autobot_shared.ollama_urls import PATH_OLLAMA_SHOW, ollama_api_url

logger = get_logger(__name__)

# Case-insensitive substrings of a model name that indicate vision support: the only evidence for a model
# behind any API but Ollama's, which do not say. CHAT_VISION_MODEL_PATTERNS replaces the list.
_DEFAULT_VISION_MODEL_PATTERNS = (
    "llava,vision,bakllava,pixtral,gpt-4o,gpt-4-turbo,gpt-4.1,gpt-5,claude,gemini,qwen-vl,qwen2-vl,qwen2.5-vl,"
    "qwen3-vl,llama-4,llama4,mistral-small-latest,mistral-medium,nova-lite,nova-pro,nova-premier"
)
VISION_MODEL_NAME_PATTERNS = tuple(
    p.strip().lower()
    for p in env_str("CHAT_VISION_MODEL_PATTERNS", _DEFAULT_VISION_MODEL_PATTERNS).split(",")
    if p.strip()
)

# TTL of a successful capability lookup, and the (shorter) back-off after a failed one.
VISION_CAPABILITY_TTL_S = env_float("CHAT_VISION_CAPABILITY_TTL_S", default=3600.0)
VISION_CAPABILITY_FAILURE_TTL_S = env_float("CHAT_VISION_CAPABILITY_FAILURE_TTL_S", default=30.0)
VISION_CAPABILITY_LOOKUP_TIMEOUT_S = env_float("CHAT_VISION_CAPABILITY_LOOKUP_TIMEOUT_S", default=5.0)
VISION_CAPABILITY_CACHE_MAX = env_int("CHAT_VISION_CAPABILITY_CACHE_MAX", default=256)

# (show_url, model) -> (expires_at monotonic, the runtime's capability list, None when the lookup gave no answer)
_cache: dict[tuple[str, str], tuple[float, frozenset[str] | None]] = {}


def model_name_suggests_vision(model_name: str) -> bool:
    """Name-substring heuristic, for a model whose provider has no route that reports capabilities."""
    name = (model_name or "").lower()
    return any(pattern in name for pattern in VISION_MODEL_NAME_PATTERNS)


async def _fetch_capabilities(show_url: str, model_name: str) -> frozenset[str] | None:
    """Ask ``/api/show``; the capability set when it lists capabilities, None when it cannot answer."""
    try:
        async with await get_http_client().post(
            show_url,
            json={"model": model_name},
            timeout=aiohttp.ClientTimeout(total=VISION_CAPABILITY_LOOKUP_TIMEOUT_S),
            guard_egress=EGRESS_POLICY,
        ) as resp:
            if resp.status != 200:
                return None
            capabilities = (await resp.json()).get("capabilities")
    except Exception as exc:  # noqa: BLE001 - a failed lookup must never fail the turn
        logger.warning(
            "[Issue #21770] capability lookup failed for %r: %s",
            model_name,
            type(exc).__name__,
        )
        return None
    if not isinstance(capabilities, list):
        return None
    return frozenset(c for c in capabilities if isinstance(c, str))


def _remember(key: tuple[str, str], value: frozenset[str] | None) -> None:
    if key not in _cache and len(_cache) >= VISION_CAPABILITY_CACHE_MAX:
        _cache.pop(next(iter(_cache)))
    ttl = VISION_CAPABILITY_TTL_S if value is not None else VISION_CAPABILITY_FAILURE_TTL_S
    _cache[key] = (time.monotonic() + ttl, value)


async def resolve_model_capabilities(model_name: str, endpoint: str) -> frozenset[str] | None:
    """The runtime's capability list for *model_name* (cached), or None when it cannot be read (#22258)."""
    if not model_name or not endpoint:
        return None
    show_url = ollama_api_url(endpoint, PATH_OLLAMA_SHOW)
    key = (show_url, model_name)
    cached = _cache.get(key)
    if cached is None or cached[0] <= time.monotonic():
        _remember(key, await _fetch_capabilities(show_url, model_name))
        cached = _cache[key]
    return cached[1]


async def resolve_model_supports_vision(model_name: str, endpoint: str) -> bool:
    """True only when the runtime lists ``vision`` for the model; an unanswered lookup is not a yes."""
    return "vision" in (await resolve_model_capabilities(model_name, endpoint) or frozenset())


async def resolve_model_supports_thinking(model_name: str, endpoint: str) -> bool:
    """True only when the runtime lists ``thinking`` for the model; an unanswered lookup sends no field (#22258)."""
    return "thinking" in (await resolve_model_capabilities(model_name, endpoint) or frozenset())


def reset_vision_capability_cache() -> None:
    """Drop every cached lookup (tests, model pulls)."""
    _cache.clear()
