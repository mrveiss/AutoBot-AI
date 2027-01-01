# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The LLM provider key names, read by both backends (#15268, shared by #17813). Pure data.

The main backend resolves them from its System vault (``services.provider_key_names`` re-exports the set) and the
SLM backend answers whether each is stored there (``api/secrets.py``).
"""

from __future__ import annotations

#: LLM provider API-key env-var names eligible for System-vault capture +
#: resolution. Each name has a real runtime reader in
#: ``llm_shared.provider_registry._populate_default_providers`` -- the actual
#: LLM-call routing path (not the adapter-listing-only AdapterRegistry).
#: HF_TOKEN / HUGGINGFACE_API_TOKEN are the HuggingFace-hosted-model tokens
#: read by that same registry (#15268) -- distinct from the SLM setup
#: wizard's unrelated ``tts_hf_token`` (TTS-worker model download, migrated
#: by Task 6a), which this module has never covered.
LLM_PROVIDER_KEY_NAMES: frozenset[str] = frozenset(
    {
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GROQ_API_KEY",
        "MISTRAL_API_KEY",
        "OPENROUTER_API_KEY",
        "NOUS_API_KEY",
        "CUSTOM_OPENAI_API_KEY",
        "HF_TOKEN",
        "HUGGINGFACE_API_TOKEN",
    }
)
