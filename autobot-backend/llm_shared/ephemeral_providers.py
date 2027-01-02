# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The providers that can be built for one run from that run's own settings (#9037)."""

from __future__ import annotations

from .base_provider import BaseProvider


def ephemeral_provider_classes() -> dict[str, type[BaseProvider]]:
    """``provider_name`` to class. Imported on use, so naming one provider's module does not load them all at start."""
    from llm_shared.providers.anthropic import AnthropicProvider
    from llm_shared.providers.bedrock import BedrockProvider
    from llm_shared.providers.custom_openai import CustomOpenAIProvider
    from llm_shared.providers.groq import GroqProvider
    from llm_shared.providers.huggingface import HuggingFaceProvider
    from llm_shared.providers.mistral import MistralProvider
    from llm_shared.providers.nous_portal import NousPortalProvider
    from llm_shared.providers.ollama_provider import OllamaProvider
    from llm_shared.providers.openai import OpenAIProvider
    from llm_shared.providers.openrouter import OpenRouterProvider
    from llm_shared.providers.vertexai import VertexAIProvider
    from llm_shared.providers.vllm_base import VLLMBaseProvider

    return {
        "anthropic": AnthropicProvider,
        "openai": OpenAIProvider,
        "ollama": OllamaProvider,
        "groq": GroqProvider,
        "mistral": MistralProvider,
        "huggingface": HuggingFaceProvider,
        "custom_openai": CustomOpenAIProvider,
        "openrouter": OpenRouterProvider,
        "nous": NousPortalProvider,
        "vllm": VLLMBaseProvider,
        "vertexai": VertexAIProvider,
        "bedrock": BedrockProvider,
    }
