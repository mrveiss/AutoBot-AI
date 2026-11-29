# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response metadata derived from an LLM response (moved out of ``api/chat.py``, which may not grow)."""

from typing import Any

from api.schemas_chat import ThinkingMetadata
from chat_workflow.reply_persistence import model_or_unknown


def thinking_metadata_of(llm_response: Any) -> ThinkingMetadata | None:
    """MVA-3090: the thinking metadata of a response (None when there is no usage to read)."""
    if not (llm_response and llm_response.usage):
        return None
    # Check for thinking_tokens in usage dict (Anthropic extended thinking)
    thinking_tokens = llm_response.usage.get("thinking_tokens") or llm_response.usage.get("cache_read_input_tokens")
    if thinking_tokens and thinking_tokens > 0:
        return ThinkingMetadata(used=True, tokens_used=thinking_tokens)
    return ThinkingMetadata(used=False, tokens_used=None)


def reply_metadata_of(llm_response: Any) -> dict:
    """The stored metadata of an assistant reply (#22123): its message type, model and token usage.

    The one builder behind ``/chat`` and ``/chat/stream`` (the latter falls back to the former), so both store the
    shape the workflow route stores. ``usage`` is the provider's own report; when it gave none the key is absent,
    never zero.
    """
    metadata = {"message_type": "llm_response", "model": model_or_unknown(getattr(llm_response, "model", None))}
    if usage := getattr(llm_response, "usage", None):
        metadata["usage"] = dict(usage)
    return metadata
