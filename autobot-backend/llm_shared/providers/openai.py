# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
OpenAI provider for the multi-provider LLM layer (#1806).

Supports chat completion and streaming for all GPT/o1 model families.
API key is read (in priority order) from:
  1. ``settings["api_key"]``
  2. Environment variable ``OPENAI_API_KEY``
  3. ConfigManager (backward-compatible path)

API keys are never logged.

Moved from llm_providers/ as part of Phase 2 consolidation (MVA-178 / GH#7637).
Consolidated onto :class:`OpenAICompatibleProvider` (#11517) — only the genuine
OpenAI deltas live here: SSOT key fallback chain, optional base_url override,
reasoning-effort mapping (#9017), and prompt-cache payload normalisation (#7368).
"""

from __future__ import annotations

from typing import Any, Dict

from autobot_shared.env_utils import env_raw
from autobot_shared.ssot_config import config
from autobot_shared.ssot_hosted_models import hosted_default_model
from constants.model_constants import (  # used in _OPENAI_MODELS list
    OPENAI_GPT4,
    OPENAI_GPT4_TURBO,
    OPENAI_GPT4O,
    OPENAI_GPT4O_MINI,
    OPENAI_GPT35_TURBO,
    OPENAI_O1_MINI,
    OPENAI_O1_PREVIEW,
)
from llm_shared.model_param_registry import is_reasoning_model
from llm_shared.models import LLMRequest
from llm_shared.structured_output import StructuredOutputMode
from llm_shared.types import ProviderType
from services.provider_key_vault import resolve_provider_key
from services.vault_bound_key import resolve_llm_api_key

from .openai_compatible import OpenAICompatibleProvider
from .reasoning_effort import map_effort_to_provider_params
from .rotating_client import KeyRotatingClientMixin

_OPENAI_MODELS = [
    OPENAI_GPT4O,
    OPENAI_GPT4O_MINI,
    OPENAI_GPT4_TURBO,
    OPENAI_GPT4,
    OPENAI_GPT35_TURBO,
    OPENAI_O1_PREVIEW,
    OPENAI_O1_MINI,
]


class OpenAIProvider(KeyRotatingClientMixin, OpenAICompatibleProvider):
    """
    OpenAI provider implementation.

    Supports chat completion and streaming for all GPT/o1 model families.
    Requires the ``openai`` package (``pip install openai``).
    """

    provider_name = ProviderType.OPENAI.value
    default_model = hosted_default_model("openai")  # #15501
    fallback_models = tuple(_OPENAI_MODELS)
    sort_params_for_cache = True  # #7368: byte-exact payloads keep prompt caching warm
    # #17305: OpenAI implements `response_format: {"type": "json_schema", ...}`,
    # so a schema on the request is enforced by the API rather than prompted for.
    structured_output_mode = StructuredOutputMode.JSON_SCHEMA
    missing_key_error = "OpenAI API key not configured. Set OPENAI_API_KEY or provide api_key in provider settings."

    def _resolve_api_key(self) -> str | None:
        """Resolve API key from settings, then the vault seam (vault first; env as a logged fallback, #15276).

        Resolved on every call, never memoized, so a rotation in ``/secrets`` reaches the next request
        (the client is rebuilt by :class:`KeyRotatingClientMixin`, #22628). A caller ``base_url`` or
        run-scoped credentials close the vault fallback: the system key never goes to their endpoint.

        Exactly two tiers -- no third bare-config retry. A prior revision of this
        method carried a second ``config.openai_api_key`` read behind a fresh
        ``ssot_config`` import (nested-submodel access, ``_ssot_config.llm.openai_api_key``),
        but ``config`` (the flat proxy) and ``config.llm`` resolve to the same
        singleton via ``AutoBotConfig.__getattr__`` delegation -- once the first read is
        falsy, the second could only ever repeat it. That tier was dead code that could
        not fire; removed rather than kept as a decoration (#15276, the same class of
        find #15269 made for ``voice_processing/realtime/openai_provider.py``).
        """
        return resolve_llm_api_key(self.settings, lambda: resolve_provider_key("OPENAI_API_KEY", config.openai_api_key))

    def _resolve_base_url(self) -> str | None:
        """Optional base URL override (Azure/OpenAI-compatible gateways)."""
        # The SDK reads OPENAI_BASE_URL when it is handed none; resolving it here tells the egress gate and the
        # response cache the endpoint really used (#23834).
        return self._get_setting("base_url") or config.openai_api_base_url or env_raw("OPENAI_BASE_URL")

    def _accepts_temperature(self, model: str) -> bool:
        """o-series reasoning models reject ``temperature`` (#22428)."""
        return not is_reasoning_model(model)

    def _max_tokens_param(self, model: str) -> str:
        """o-series reasoning models require ``max_completion_tokens`` (#22263)."""
        return "max_completion_tokens" if is_reasoning_model(model) else "max_tokens"

    def _extra_params(self, request: LLMRequest) -> Dict[str, Any]:
        """#9017: merge reasoning_effort params (e.g. ``{"reasoning_effort": "high"}`` for o1/o3)."""
        api_kwargs: Dict[str, Any] = request.metadata.get("api_kwargs") or {}
        return map_effort_to_provider_params(api_kwargs.get("reasoning_effort"), self.provider_name)


__all__ = ["OpenAIProvider"]
