# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Nous Portal Provider - Access Nous Research's curated open-source LLM models.

Issue #4341: Model Provider Flexibility & Vendor-Agnostic Switching

Configuration:
  - api_key: HuggingFace API token or custom endpoint key
  - base_url: Custom API base URL (e.g., for self-hosted Nous models)
  - default_model: Default model name

Moved from llm_providers/ as part of Phase 2 consolidation (MVA-178 / GH#7637).
Consolidated onto :class:`OpenAICompatibleProvider` (#11517) — only the genuine
deltas live here: the HF token fallback chain, the HF inference base URL,
a 2048 default ``max_tokens``, and penalty-param forwarding from
``metadata["api_kwargs"]``.
"""

from __future__ import annotations

from autobot_shared.ssot_config import config
from llm_shared.types import ProviderType
from services.vault_bound_key import resolve_llm_api_key

from .openai_compatible import OpenAICompatibleProvider
from .rotating_client import KeyRotatingClientMixin

#: HF inference endpoints reject unbounded generations: a provider cap, not the global
#: max_tokens default it happens to equal (#19730, maintainer decision).
NOUS_MAX_TOKENS_CAP = 2048

NOUS_MODELS = [
    "NousResearch/Nous-Hermes-2-Mixtral-8x7B-DPO",
    "NousResearch/Nous-Hermes-2-Mistral-7B-DPO",
    "NousResearch/Nous-Hermes-2-Vision-7B",
    "NousResearch/Nous-Hermes-Llama2-7b",
    "NousResearch/Nous-Hermes-Llama2-13b",
]


class NousPortalProvider(KeyRotatingClientMixin, OpenAICompatibleProvider):
    """
    Nous Portal provider implementation.

    Provides access to curated open-source LLM models from Nous Research.
    Requires: openai package (pip install openai)
              HF_TOKEN or custom API key in environment
    """

    provider_name = ProviderType.NOUS.value
    default_model = NOUS_MODELS[0]
    fallback_models = tuple(NOUS_MODELS)
    default_max_tokens = NOUS_MAX_TOKENS_CAP
    forward_penalty_params = True
    missing_key_error = "Nous API key not found. Set HF_TOKEN or provide api_key in settings."

    def _resolve_api_key(self) -> str | None:
        """Explicit ``api_key``, then vault NOUS_API_KEY, HF_TOKEN, HUGGINGFACE_API_TOKEN, on every call (#22628).

        The vault order matches the registration order (#15268). A caller ``base_url`` or run-scoped
        credentials close the vault fallback, so the system key is never sent to their endpoint.
        """
        from services.provider_key_vault import resolve_provider_key

        return resolve_llm_api_key(
            self.settings,
            lambda: resolve_provider_key("NOUS_API_KEY", config.nous_api_key)
            or resolve_provider_key("HF_TOKEN", config.hf_token)
            or resolve_provider_key("HUGGINGFACE_API_TOKEN", config.huggingface_api_token),
        )

    def _resolve_base_url(self) -> str:
        """Resolve base URL with the HF inference default."""
        if self._base_url:
            return self._base_url
        default_url = "https://api-inference.huggingface.co/v1"
        self._base_url = self._get_setting("base_url") or config.nous_api_base_url or default_url
        return self._base_url


__all__ = ["NousPortalProvider", "NOUS_MODELS"]
