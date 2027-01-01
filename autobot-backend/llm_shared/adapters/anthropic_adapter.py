# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Anthropic Adapter - Adapter for external Anthropic API (#1403).

Delegates execution to ``llm_shared.providers.anthropic.AnthropicProvider``
which owns the canonical Claude implementation (extended thinking, beta headers,
think-block stripping, OTel tracing).  This adapter's sole responsibility is the
``test_environment()`` diagnostic method used by ``api/adapters.py``.
"""

from typing import Any, Dict, List

from autobot_shared.ssot_config import config
from services.provider_key_vault import resolve_provider_key
from services.vault_bound_key import resolve_llm_api_key

from .base import AdapterConfig, DiagnosticLevel, DiagnosticMessage, ProviderAdapter


class AnthropicAdapter(ProviderAdapter):
    """Adapter for the Anthropic Claude API (#1403).

    All inference is delegated to ``llm_providers.AnthropicProvider`` so there
    is a single implementation of the Anthropic request/response logic.
    """

    vendor = "Anthropic"

    def __init__(self, config: AdapterConfig | None = None):
        super().__init__("anthropic_api", config)

    def _make_provider(self, settings: Dict[str, Any]):
        from llm_shared.providers.anthropic import AnthropicProvider

        return AnthropicProvider(settings=settings)

    def _resolved_api_key(self):
        return resolve_llm_api_key(
            {"api_key": self._explicit_key()},
            lambda: resolve_provider_key("ANTHROPIC_API_KEY", config.anthropic_api_key),
        )

    def _static_models(self) -> List[str]:
        from llm_shared.providers.anthropic import _ANTHROPIC_MODELS

        return list(_ANTHROPIC_MODELS)

    async def _check(self, provider: Any) -> tuple[List[str], DiagnosticMessage]:
        """Authentication is asked directly; the model list comes from the verdict."""
        available = await provider.is_available()
        return [], DiagnosticMessage(
            level=DiagnosticLevel.INFO if available else DiagnosticLevel.ERROR,
            message="API authentication successful" if available else "API check failed",
        )


__all__ = ["AnthropicAdapter"]
