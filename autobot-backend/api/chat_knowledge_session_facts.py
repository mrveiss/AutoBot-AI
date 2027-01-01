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
from typing import Dict, Iterable, List

from fastapi import APIRouter, Depends, HTTPException, Request

from api.schemas_knowledge import MarkFactsPreservedRequest, PreserveSessionFactsResponse, SessionFactsResponse
from api.user_management.dependencies import get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from constants.threshold_constants import CategoryDefaults
from knowledge.search_filters import filter_for_caller

logger = get_logger(__name__)

router = APIRouter(tags=["chat_knowledge"])


async def _readable_facts(knowledge_base, fact_ids: Iterable[str], current_user) -> List[Dict]:
    """Those of *fact_ids* that exist and the caller may read, loaded by the batch reader."""
    loaded = await knowledge_base._get_facts_by_ids(sorted(set(fact_ids)))
    rows = [{**fact, "id": fact["fact_id"], "metadata": fact.get("metadata") or {}} for fact in loaded]
    return await filter_for_caller(rows, knowledge_base, current_user)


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
        readable = await _readable_facts(knowledge_base, fact_ids, current_user)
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

            # A write changes only the fields it names (#24316)
            metadata = {
                "important": preserve,
                "preserve": preserve,
                "preserved_at": preserve_time,
                "preserved_from_deletion": True,
            }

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
            errors.append(f"Unexpected error: {str(result)}")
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
            else:
                errors.append(f"Error with fact {fact_id}: {error_msg}")
            failed_count += 1

    return updated_count, failed_count, errors


async def _preserve_readable(knowledge_base, session_id: str, body, current_user) -> list:
    """Mark the requested facts; one the caller may not read answers as a missing one."""
    readable = {fact["id"] for fact in await _readable_facts(knowledge_base, body.fact_ids, current_user)}
    preserve_time = datetime.now(tz=timezone.utc).isoformat()
    semaphore = asyncio.Semaphore(20)
    marked = await asyncio.gather(
        *[
            _preserve_single_fact(knowledge_base, fid, session_id, body.preserve, preserve_time, semaphore)
            for fid in dict.fromkeys(body.fact_ids)  # one named twice would refuse itself
            if fid in readable
        ],
        return_exceptions=True,
    )
    missing = [
        {"status": "error", "fact_id": fid, "error": "not_found"} for fid in body.fact_ids if fid not in readable
    ]
    return [*marked, *missing]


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
    when deleting a conversation.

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
        results = await _preserve_readable(knowledge_base, session_id, body, current_user)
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
