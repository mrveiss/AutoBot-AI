# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Ollama origins chat posts to are internal origins (#23502).

``capped_llm_post`` sends the chat request under ``EGRESS_POLICY``, which admits only origins in
:mod:`autobot_shared.egress_allowlist` and demands a public address of anything else. The chat endpoint is
server-chosen, but is not always the SSOT ``ollama_url``: the config manager's ``backend.llm.ollama.endpoint``
and ``gpu_endpoint`` and the SLM-discovered Ollama host reach it too. This provider lists those so chat keeps
working on a private-network deployment; the SSOT ``ollama_gpu_endpoint`` is a static origin there.

Every origin is shaped by :func:`autobot_shared.egress_allowlist.strict_origin`. Nothing here makes a network
call: the config manager is in memory and the SLM answer is read from the discovery cache only.
"""

from __future__ import annotations

from typing import List

from autobot_shared.egress_allowlist import (
    invalidate_internal_origin_cache,
    register_internal_origin_provider,
    strict_origin,
)
from autobot_shared.logging_manager import get_logger
from dependencies import provide_config_manager

logger = get_logger(__name__)

SLM_OLLAMA_SERVICE = "ollama"


def _config_origins() -> List[str]:
    """Strict origins of ``backend.llm.ollama.endpoint`` and ``.gpu_endpoint`` in the config manager."""
    ollama_cfg = provide_config_manager().get_nested("backend.llm.ollama", {}) or {}
    urls = (ollama_cfg.get("endpoint"), ollama_cfg.get("gpu_endpoint"))
    return [origin for origin in map(strict_origin, urls) if origin]


def _slm_cached_origins() -> List[str]:
    """Strict origin of the SLM-discovered Ollama URL, from the discovery cache only (never a fetch)."""
    from services.slm_client import _discovery_cache

    origin = strict_origin(_discovery_cache.get(SLM_OLLAMA_SERVICE))
    return [origin] if origin else []


async def _ollama_origins() -> List[str]:
    """The provider: the config-manager origins, plus the SLM one when discovery has cached it."""
    origins = _config_origins()
    try:
        origins += _slm_cached_origins()
    except Exception as exc:  # the SLM client is optional in a standalone backend: config origins still apply
        logger.debug("SLM Ollama discovery cache unreadable: %s", exc)
    return origins


async def discover_ollama_url() -> str:
    """``discover_service("ollama")``, then make the egress policy see the host it just returned."""
    from services.slm_client import discover_service

    url = await discover_service(SLM_OLLAMA_SERVICE)
    invalidate_internal_origin_cache()  # a provider result cached before this discovery lacks the origin
    return url


register_internal_origin_provider(_ollama_origins)
