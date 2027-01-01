# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
OpenAI Adapter - Adapter wrapping llm_providers.OpenAIProvider (#1403).

Delegates execution to ``llm_providers.OpenAIProvider`` which owns the
canonical OpenAI implementation (OTel tracing, circuit breaker, streaming).
This adapter's sole responsibility is the ``test_environment()`` diagnostic
method used by ``api/adapters.py``.
"""

from typing import Any, Dict, List

from autobot_shared.ssot_config import config
from services.provider_key_vault import resolve_provider_key
from services.vault_bound_key import resolve_llm_api_key

from .base import AdapterConfig, DiagnosticMessage, ProviderAdapter


class OpenAIAdapter(ProviderAdapter):
    """Adapter wrapping the canonical OpenAIProvider (#1403)."""

    vendor = "OpenAI"

    def __init__(self, config: AdapterConfig | None = None):
        super().__init__("openai_api", config)

    def _make_provider(self, settings: Dict[str, Any]):
        from llm_shared.providers.openai import OpenAIProvider

        return OpenAIProvider(settings=settings)

    def _resolved_api_key(self) -> str | None:
        return resolve_llm_api_key(
            {"api_key": self._explicit_key()}, lambda: resolve_provider_key("OPENAI_API_KEY", config.openai_api_key)
        )

    async def _verdict(self, diagnostics: List[DiagnosticMessage], models: List[str]) -> tuple[bool, List[str]]:
        """Healthy only when models were named; at most 50 are reported, and no second try."""
        return len(models) > 0, models[:50]


__all__ = ["OpenAIAdapter"]
