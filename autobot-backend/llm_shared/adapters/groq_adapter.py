# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Groq Adapter - Adapter for the Groq inference API (#4096).

Delegates execution to ``llm_providers.GroqProvider`` which owns the canonical
Groq implementation (async client, streaming, fallback model list).  This
adapter's sole responsibility is the ``test_environment()`` diagnostic method
used by ``api/adapters.py``.
"""

from typing import Any, Dict, List

from autobot_shared.ssot_config import config
from services.provider_key_vault import resolve_provider_key
from services.vault_bound_key import resolve_llm_api_key

from .base import AdapterConfig, ProviderAdapter


class GroqAdapter(ProviderAdapter):
    """Adapter for the Groq inference API (#4096).

    All inference is delegated to ``llm_providers.GroqProvider`` so there is a
    single implementation of the Groq request/response logic.
    """

    vendor = "Groq"

    def __init__(self, config: AdapterConfig | None = None):
        super().__init__("groq_api", config)

    def _make_provider(self, settings: Dict[str, Any]):
        from llm_shared.providers.groq import GroqProvider

        return GroqProvider(settings=settings)

    def _resolved_api_key(self):
        return resolve_llm_api_key(
            {"api_key": self._explicit_key()}, lambda: resolve_provider_key("GROQ_API_KEY", config.groq_api_key)
        )

    def _static_models(self) -> List[str]:
        from llm_shared.providers.groq import GROQ_MODELS

        return list(GROQ_MODELS)


__all__ = ["GroqAdapter"]
