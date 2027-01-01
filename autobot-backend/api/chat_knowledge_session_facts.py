# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The facts a chat session created: list them, and mark those to keep before the chat is deleted (#547).

``api/chat_knowledge.py`` mounts this router onto its own, so its ownership check covers these routes (#17722).
``KnowledgeBase.get_facts_by_session`` returns fact ids; the facts are loaded in one batch and read through the
caller's knowledge visibility.
"""

import asyncio
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Set

from fastapi import APIRouter, Depends, HTTPException, Request

from api.chat_session_sharing import validate_session_owner
from api.schemas_knowledge import MarkFactsPreservedRequest, PreserveSessionFactsResponse, SessionFactsResponse
from api.user_management.dependencies import get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from constants.threshold_constants import CategoryDefaults
from knowledge.search_filters import can_write_fact, filter_for_caller

logger = get_logger(__name__)

router = APIRouter(tags=["chat_knowledge"])


async def _load_facts(knowledge_base, fact_ids: Iterable[str]) -> List[Dict]:
    """Those of *fact_ids* that exist, loaded by the batch reader."""
    loaded = await knowledge_base._get_facts_by_ids(sorted(set(fact_ids)))
    return [{**fact, "id": fact["fact_id"], "metadata": fact.get("metadata") or {}} for fact in loaded]


def _fact_item(fact: Dict) -> Dict:
    """One fact as the delete dialog shows it."""
    content, metadata = fact.get("content", ""), fact["metadata"]
    return {
        "id": fact["id"],
        "content": content[:200] + ("..." if len(content) > 200 else ""),
        "full_content": content,
        "category": metadata.get("category", CategoryDefaults.GENERAL),
        "tags": metadata.get("tags", []),
        "important": metadata.get("important", False),
        "preserve": metadata.get("preserve", False),
        "created_at": metadata.get("created_at") or fact.get("timestamp"),
    }


@router.get("/chat/sessions/{session_id}/facts", response_model=SessionFactsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_session_facts",
    error_code_prefix="CHAT_KB",
)
async def get_session_facts(session_id: str, request: Request, current_user=Depends(get_current_user)):
    """
    Get all knowledge base facts created during a specific session.

    Issue #547: This endpoint allows the frontend to preview facts
    that will be deleted when a conversation is deleted.

    Args:
        session_id: Chat session ID to get facts for

    Returns:
        List of facts with their metadata
    """
    # Get knowledge base from app state
    knowledge_base = getattr(request.app.state, "knowledge_base", None)
    if not knowledge_base:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    try:
        fact_ids = await knowledge_base.get_facts_by_session(session_id, raise_on_error=True)
        readable = await filter_for_caller(await _load_facts(knowledge_base, fact_ids), knowledge_base, current_user)
        formatted_facts = [_fact_item(fact) for fact in readable]

        return {
            "status": "success",
            "session_id": session_id,
            "fact_count": len(formatted_facts),
            "facts": formatted_facts,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get facts for session %s: %s", session_id, e)
        raise HTTPException(status_code=500, detail="Internal server error")


async def _preserve_single_fact(
    knowledge_base,
    fact_id: str,
    session_id: str,
    preserve: bool,
    preserve_time: str,
    semaphore: asyncio.Semaphore,
) -> dict:
    """Preserve a single fact with bounded concurrency."""
    async with semaphore:
        try:
            fact = await asyncio.to_thread(knowledge_base.get_fact, fact_id)  # #16670: synchronous
            if not fact:
                return {"status": "error", "fact_id": fact_id, "error": "not_found"}

            fact_session = await knowledge_base.get_session_for_fact(fact_id)
            if fact_session != session_id:
                return {"status": "error", "fact_id": fact_id, "error": "wrong_session"}

            metadata = fact.get("metadata", {})
            metadata["important"] = preserve
            metadata["preserve"] = preserve
            metadata["preserved_at"] = preserve_time
            metadata["preserved_from_deletion"] = True

            result = await knowledge_base.update_fact(fact_id=fact_id, metadata=metadata)
            if result.get("status") == "success":  # #16670: a failed update is a (truthy) dict too
                return {"status": "success", "fact_id": fact_id}
            else:
                return {"status": "error", "fact_id": fact_id, "error": "update_failed"}

        except Exception as e:
            logger.error(f"Error preserving fact {fact_id}: {e}")
            return {
                "status": "error",
                "fact_id": fact_id,
                "error": "Internal server error",
            }


def _count_preserve_results(results: list, session_id: str) -> tuple[int, int, list]:
    """Count results and collect error messages."""
    errors = []
    updated_count = 0
    failed_count = 0

    for result in results:
        if isinstance(result, Exception):
            errors.append(f"Unexpected error: {type(result).__name__}")
            failed_count += 1
        elif result.get("status") == "success":
            updated_count += 1
        else:
            error_msg = result.get("error", "unknown")
            fact_id = result.get("fact_id", "unknown")
            if error_msg == "not_found":
                errors.append(f"Fact {fact_id} not found")
            elif error_msg == "wrong_session":
                errors.append(f"Fact {fact_id} does not belong to session {session_id}")
            elif error_msg == "not_allowed":
                errors.append(f"Fact {fact_id} cannot be changed by this account")
            else:
                errors.append(f"Error with fact {fact_id}: {error_msg}")
            failed_count += 1

    return updated_count, failed_count, errors


async def _may_delete_chat(session_id: str, request: Request) -> bool:
    """Whether the delete route would let this caller delete the chat; the router's check alone does not say so.

    Its ``owner_match`` is enough. Anyone else it let in (a person the chat is shared with) is asked the delete
    route's own question, whose answer depends on the enforcement mode.
    """
    access = getattr(request.state, "chat_access", {})
    if access.get("chat_id") == session_id and access.get("reason") == "owner_match":
        return True
    try:
        await validate_session_owner(session_id, request)
    except HTTPException as refused:
        if refused.status_code not in (403, 404):
            raise
        return False
    return True


def _ownerless_of_chat(metadata: Dict, session_id: str) -> bool:
    """An entry this chat created that has no recorded owner."""
    owned = metadata.get("owner_id") or metadata.get("user_id")
    return not owned and metadata.get("source_session_id") == session_id


async def _markable(loaded: List[Dict], session_id: str, current_user, request: Request) -> Set[str]:
    """A mark follows the same permission as the entry (``can_write_fact``).

    The chat's ownerless entries may also be marked by whoever may delete the chat.
    """
    writable = {fact["id"] for fact in loaded if can_write_fact(fact["metadata"], current_user)}
    ownerless = {fact["id"] for fact in loaded if _ownerless_of_chat(fact["metadata"], session_id)} - writable
    if ownerless and await _may_delete_chat(session_id, request):
        return writable | ownerless
    return writable


async def _mark_refusals(knowledge_base, session_id: str, body, current_user, request: Request) -> Dict[str, str]:
    """Why each requested fact is not marked; one the caller may neither read nor mark answers as a missing one."""
    loaded = await _load_facts(knowledge_base, body.fact_ids)
    known = {fact["id"] for fact in await filter_for_caller(loaded, knowledge_base, current_user)}
    allowed = await _markable(loaded, session_id, current_user, request)
    return {fid: "not_allowed" if fid in known else "not_found" for fid in body.fact_ids if fid not in allowed}


async def _mark_facts(knowledge_base, session_id: str, body, current_user, request: Request) -> list:
    """Mark the requested facts the caller may mark, and answer each of the others with its reason."""
    refusals = await _mark_refusals(knowledge_base, session_id, body, current_user, request)
    preserve_time = datetime.now(tz=timezone.utc).isoformat()
    semaphore = asyncio.Semaphore(20)
    marked = await asyncio.gather(
        *[
            _preserve_single_fact(knowledge_base, fid, session_id, body.preserve, preserve_time, semaphore)
            for fid in body.fact_ids
            if fid not in refusals
        ],
        return_exceptions=True,
    )
    refused = [{"status": "error", "fact_id": fid, "error": reason} for fid, reason in refusals.items()]
    return [*marked, *refused]


@router.post("/chat/sessions/{session_id}/facts/preserve", response_model=PreserveSessionFactsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="preserve_session_facts",
    error_code_prefix="CHAT_KB",
)
async def preserve_session_facts(
    session_id: str, request: Request, body: MarkFactsPreservedRequest, current_user=Depends(get_current_user)
):
    """
    Mark specific facts as preserved/important before session deletion.

    Issue #547: This allows users to select which facts to keep
    when deleting a conversation. Marks follow the same permission as the entry (#24251).

    Uses parallel processing with semaphore for optimal performance.

    Args:
        session_id: Chat session ID
        body: Request body with fact_ids and preserve flag

    Returns:
        Update result with counts
    """
    if len(body.fact_ids) > 100:
        raise HTTPException(status_code=400, detail="Maximum 100 facts can be preserved at once")

    knowledge_base = getattr(request.app.state, "knowledge_base", None)
    if not knowledge_base:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    try:
        results = await _mark_facts(knowledge_base, session_id, body, current_user, request)
        updated_count, failed_count, errors = _count_preserve_results(results, session_id)

        return {
            "status": "success" if failed_count == 0 else "partial",
            "session_id": session_id,
            "updated_count": updated_count,
            "failed_count": failed_count,
            "errors": errors if errors else None,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to preserve facts for session {session_id}: {e}")
        raise HTTPException(status_code=500, detail="Internal server error")
