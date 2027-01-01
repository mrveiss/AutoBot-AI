# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a chat turn answers when no model does: the knowledge passages that match it (#24536).

No text is generated. The passages are the ones the turn's own retrieval kept, so the read filter, the content
firewall, the quarantine and the budget have already been applied. One search runs here only when the turn did not
search, or its search failed.

The message has its own type, ``KNOWLEDGE_LOOKUP_TYPE``, in the stream and in the store, and again as
``metadata.message_type``, which the chat page reads. No model reads a stored message of that type as conversation
(``message_schema.NOTICE_MESSAGE_TYPES``, ``turn_projection``).
"""

from __future__ import annotations

from typing import Any, Dict, List

from async_chat_workflow import WorkflowMessage
from autobot_shared.embedding_model import SEARCH_FAILED_NOTE
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from chat_history.message_schema import KNOWLEDGE_LOOKUP_TYPE

from .answer_sources import kb_source
from .models import LLMIterationContext
from .turn_identity import turn_kb_principal

logger = get_logger(__name__)

#: The first paragraph of the message. The chat page shows it from ``chat.knowledgeLookup.*`` in the reader's language.
FOUND_TEXT = "No language model is available. These passages from the knowledge base match your question:"
NOTHING_FOUND_TEXT = "No language model is available, and the knowledge base has no matching passage to show."


async def lookup_items(manager: Any, ctx: LLMIterationContext) -> List[Any] | None:
    """The lookup as the items of one model pass, or None when the model's own error must be shown.

    A delegate gets none: a model reads its text, and would take the passages for the delegate's answer.
    """
    if "delegation_depth" in ctx.context:
        return None
    passages = await _passages(manager, ctx)
    return None if passages is None else [_lookup_message(passages), (None, None)]


async def _passages(manager: Any, ctx: LLMIterationContext) -> List[Dict[str, Any]] | None:
    """The turn's passages, ``[]`` when a search found none, None when nothing was searched."""
    kept = [citation for citation in ctx.rag_citations or [] if citation.get("content")]
    if kept:
        return kept
    service = getattr(manager, "knowledge_service", None)
    if service is None or not ctx.context.get("use_knowledge", True):
        return None
    return [] if _turn_found_nothing(service, ctx) else await _search_once(manager, ctx)


def _turn_found_nothing(service: Any, ctx: LLMIterationContext) -> bool:
    """True when this turn did search and its search worked, so that no passage means no match."""
    if ctx.context.get("lightweight_mode_used") or SEARCH_FAILED_NOTE in (ctx.initial_prompt or ""):
        return False
    return service.detect_query_intent(ctx.message or "").should_use_knowledge


async def _search_once(manager: Any, ctx: LLMIterationContext) -> List[Dict[str, Any]] | None:
    """The turn's retrieval call, as the same reader, without the step that skips a search; None when it fails."""
    try:
        session = await manager.get_or_create_session(ctx.session_id)
        _, citations, _, _ = await manager.knowledge_service.conversation_aware_retrieve(
            query=ctx.message or "",
            conversation_history=session.conversation_history or [],
            force_retrieval=True,
            principal=turn_kb_principal(ctx.context),
            budget=True,
            model_name=ctx.selected_model,
        )
    except Exception as exc:  # noqa: BLE001 - the model's own error is shown instead
        logger.warning("Knowledge lookup without a model failed: %s", describe_failure(exc))
        return None
    return [citation for citation in citations if citation.get("content")]


def _passage_text(number: int, citation: Dict[str, Any]) -> str:
    """One passage under the name of its source."""
    source = kb_source(citation)
    name = " ".join(str(source["title"] or source["id"]).split())
    return f"**{number}. {name}**\n\n{str(citation['content']).strip()}"


def _lookup_message(passages: List[Dict[str, Any]]) -> WorkflowMessage:
    """The turn's answer: the passages with their sources, or that there are none."""
    lead = FOUND_TEXT if passages else NOTHING_FOUND_TEXT
    texts = [_passage_text(number, citation) for number, citation in enumerate(passages, 1)]
    return WorkflowMessage(
        type=KNOWLEDGE_LOOKUP_TYPE,
        content="\n\n".join([lead, *texts]),
        metadata={
            "message_type": KNOWLEDGE_LOOKUP_TYPE,
            "citations": [kb_source(citation) for citation in passages],
        },
    )
