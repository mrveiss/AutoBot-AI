# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response metadata derived from an LLM response (moved out of ``api/chat.py``, which may not grow)."""

from types import SimpleNamespace
from typing import Any

from api.schemas_chat import ThinkingMetadata
from autobot_shared.ssot_constants import CategoryDefaults
from chat_workflow.reply_persistence import stamp_model, stamp_usage
from llm_shared.models import INCOMPLETE_FINISH_REASON
from type_defs.common import MessageTypes


def thinking_metadata_of(llm_response: Any) -> ThinkingMetadata | None:
    """MVA-3090: the thinking metadata of a response (None when there is no usage to read)."""
    if not (llm_response and llm_response.usage):
        return None
    # Check for thinking_tokens in usage dict (Anthropic extended thinking)
    thinking_tokens = llm_response.usage.get("thinking_tokens") or llm_response.usage.get("cache_read_input_tokens")
    if thinking_tokens and thinking_tokens > 0:
        return ThinkingMetadata(used=True, tokens_used=thinking_tokens)
    return ThinkingMetadata(used=False, tokens_used=None)


def reply_metadata_of(llm_response: Any, extra: dict | None = None) -> dict:
    """The stored metadata of an assistant reply (#22123): its message type, model and token usage.

    The one builder behind ``/chat``, ``/chat/stream`` and the AI-stack route. Model and usage are stamped by the
    workflow route's own rules (``stamp_model`` / ``stamp_usage``): usage is the provider's own report, and when it
    gave none the key is absent, never zero. *extra* keys (e.g. the AI-stack ``source``) are kept.
    ``finish_reason`` is present only on an answer that stopped early; ``/chat`` keeps that text (#24603).
    """
    entry = {
        "sender": CategoryDefaults.ROLE_ASSISTANT,
        "metadata": {**(extra or {}), "message_type": MessageTypes.LLM_RESPONSE.value},
    }
    stamp_model(entry, getattr(llm_response, "model", None))
    stamp_usage(entry, getattr(llm_response, "usage", None))
    if getattr(llm_response, "finish_reason", None) == INCOMPLETE_FINISH_REASON:
        entry["metadata"]["finish_reason"] = INCOMPLETE_FINISH_REASON
    return entry["metadata"]


def ai_stack_reply_metadata(ai_stack_response: dict, include_reasoning: bool) -> dict:
    """Stored metadata of an AI-stack reply: its ``source`` keys plus ``reply_metadata_of`` over what it reports.

    The AI-stack response is a plain dict that may or may not carry ``model`` / ``usage``; absent ones stay absent
    (model falls to ``unknown``, usage is never zero).
    """
    extra = {
        "source": "ai_stack",
        "agent_used": ai_stack_response.get("agent", "chat"),
        "confidence": ai_stack_response.get("confidence", 0.8),
        "reasoning": ai_stack_response.get("reasoning") if include_reasoning else None,
    }
    reported = SimpleNamespace(model=ai_stack_response.get("model"), usage=ai_stack_response.get("usage"))
    return reply_metadata_of(reported, extra)
