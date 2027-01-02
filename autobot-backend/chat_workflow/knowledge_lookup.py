# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a chat turn answers when no model does: the knowledge passages that match it (#24536).

No text is generated. The passages are the ones the turn's own retrieval kept, so the read filter, the content
firewall and the quarantine have already been applied. A turn that kept none gets one search here, by the same function
as the same reader. An empty turn does not say why it is empty: it may not have searched, its search may have failed,
or the prompt budget may have left no passage. So "nothing found" is said only when this search ran and found nothing.
No model reads a lookup, so this search has no prompt budget.

The message has its own type, ``KNOWLEDGE_LOOKUP_TYPE``, in the stream and in the store, and again as
``metadata.message_type``, which the chat page reads. No model reads a stored message of that type as conversation
(``message_schema.NOTICE_MESSAGE_TYPES``, ``turn_projection``).
"""

from __future__ import annotations

from typing import Any, Dict, List

from async_chat_workflow import WorkflowMessage
from autobot_shared.logging_manager import get_logger
from autobot_shared.partial_search import DEGRADED_KEY, was_degraded
from autobot_shared.security.failure_description import describe_failure
from chat_history.message_schema import KNOWLEDGE_LOOKUP_TYPE, message_text, message_type

from .answer_sources import kb_source
from .models import LLMIterationContext
from .turn_identity import turn_kb_principal

logger = get_logger(__name__)

#: The first paragraph of the message. The chat page shows it from ``chat.knowledgeLookup.*`` in the reader's language.
FOUND_TEXT = "No language model is available. These passages from the knowledge base match your question:"
NOTHING_FOUND_TEXT = "No language model is available, and the knowledge base has no matching passage to show."
#: The second paragraph when part of the search failed; the page shows it from ``chat.knowledgeLookup.partial``.
PARTIAL_TEXT = "Part of the search failed, so these may not be all the passages that match."


def is_lookup(message: Dict[str, Any]) -> bool:
    """Whether a stored message is a lookup, by either of the places that hold its type."""
    metadata = message.get("metadata")
    marked = isinstance(metadata, dict) and metadata.get("message_type") == KNOWLEDGE_LOOKUP_TYPE
    return marked or message_type(message) == KNOWLEDGE_LOOKUP_TYPE


def shareable_text(message: Dict[str, Any]) -> str:
    """The text of a stored message for someone who may not be allowed to read what a lookup found.

    A lookup gives its first sentence only, and never stored text: its passages and source names were read with the
    rights of the person who asked. Every other message gives its text.
    """
    if not is_lookup(message):
        return message_text(message)
    return NOTHING_FOUND_TEXT if message_text(message) == NOTHING_FOUND_TEXT else FOUND_TEXT


async def lookup_items(manager: Any, ctx: LLMIterationContext) -> List[Any] | None:
    """The lookup as the items of one model pass, or None when the model's own error must be shown.

    A delegate gets none: a model reads its text, and would take the passages for the delegate's answer.
    """
    if "delegation_depth" in ctx.context:
        return None
    passages = await _passages(manager, ctx)
    return None if passages is None else [_lookup_message(passages), (None, None)]


async def _passages(manager: Any, ctx: LLMIterationContext) -> List[Dict[str, Any]] | None:
    """The turn's passages, ``[]`` when the search here found none, None when there was no working search."""
    kept = [citation for citation in ctx.rag_citations or [] if citation.get("content")]
    if kept:
        return kept
    if getattr(manager, "knowledge_service", None) is None or not ctx.context.get("use_knowledge", True):
        return None
    return await _search_once(manager, ctx)


async def _search_once(manager: Any, ctx: LLMIterationContext) -> List[Dict[str, Any]] | None:
    """The turn's retrieval call, as the same reader, never skipped and without a budget; None when it fails."""
    try:
        session = await manager.get_or_create_session(ctx.session_id)
        _, citations, _, _ = await manager.knowledge_service.conversation_aware_retrieve(
            query=ctx.message or "",
            conversation_history=session.conversation_history or [],
            force_retrieval=True,
            principal=turn_kb_principal(ctx.context),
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
    lead = [FOUND_TEXT if passages else NOTHING_FOUND_TEXT]
    partial = was_degraded(passages)
    if partial:
        lead.append(PARTIAL_TEXT)
    texts = [_passage_text(number, citation) for number, citation in enumerate(passages, 1)]
    return WorkflowMessage(
        type=KNOWLEDGE_LOOKUP_TYPE,
        content="\n\n".join([*lead, *texts]),
        metadata={
            "message_type": KNOWLEDGE_LOOKUP_TYPE,
            "citations": [kb_source(citation) for citation in passages],
            **({DEGRADED_KEY: True} if partial else {}),
        },
    )
