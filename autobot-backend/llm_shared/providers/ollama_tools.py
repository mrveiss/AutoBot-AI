# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which Ollama models take a ``tools`` field in ``/api/chat`` (split from ``ollama.py``, which has a size cap)."""

_OLLAMA_TOOL_CAPABLE_MODELS: frozenset[str] = frozenset(
    {
        "llama3.1",
        "llama3.2",
        "llama3.3",
        "mistral-nemo",
        "mistral-large",
        "qwen2.5",
        "firefunction-v2",
    }
)


def model_supports_tools(model: str) -> bool:
    """Whether *model* (any tag) is one of the Ollama models known to accept ``tools``."""
    model_lower = model.lower()
    return any(capable in model_lower for capable in _OLLAMA_TOOL_CAPABLE_MODELS)
