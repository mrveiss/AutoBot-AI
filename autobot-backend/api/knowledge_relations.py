# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Knowledge Base Relations API - Unified Graph + Vector Knowledge System

This API exposes the relation capabilities added to KnowledgeBase,
enabling a unified knowledge system that combines:
- Vector similarity search (ChromaDB)
- Graph-based relations between facts
- Hybrid search combining both

This eliminates the need for a separate AutoBotMemoryGraph system.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.schemas_knowledge import (
    CreateRelationRequest,
    DeleteRelationRequest,
    HybridSearchRequest,
    KnowledgeRelationResultResponse,
    KnowledgeRelationTypesResponse,
    TraverseRequest,
)
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.relations import KB_RELATION_TYPES
from knowledge.search_filters import filter_for_caller, parse_fact_metadata
from knowledge.serving import is_servable_unquarantined, servable
from knowledge_factory import get_or_create_knowledge_base

logger = get_logger(__name__)

# Issue #380: Module-level frozenset for valid relation directions
_VALID_DIRECTIONS = frozenset({"outgoing", "incoming", "both"})

router = APIRouter(
    tags=["knowledge-relations"],
    dependencies=[Depends(check_admin_permission)],
)


# ============================================================================
# Pydantic Models
# ============================================================================


# ============================================================================
# API Endpoints
# ============================================================================


def _relation_result(result: dict, fallback: str) -> dict:
    if result.get("success"):
        return result
    message = result.get("message", fallback)
    if message == FACT_NOT_FOUND:
        raise HTTPException(status_code=400, detail=result)
    raise HTTPException(status_code=400, detail=message)


@router.post("/create", response_model=KnowledgeRelationResultResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_fact_relation",
    error_code_prefix="KNOWLEDGE_REL",
)
async def create_fact_relation(req: Request, body: CreateRelationRequest):
    """
    Create a bidirectional relation between two facts.

    This enables graph-based knowledge retrieval alongside vector search.

    Valid relation types are served by GET /api/knowledge/relations/types,
    which reads the canonical vocabulary directly. They are deliberately not
    restated here: the hand-maintained copy that used to live in this docstring
    had already drifted from the vocabulary it documented (#13452).

    The legacy spelling "relates_to" is still accepted and is stored as its
    canonical name "related_to".
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    result = await kb.create_fact_relation(
        source_fact_id=body.source_fact_id,
        target_fact_id=body.target_fact_id,
        relation_type=body.relation_type,
        metadata=body.metadata,
    )

    return _relation_result(result, "Failed to create relation")


@router.delete("/delete", response_model=KnowledgeRelationResultResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_fact_relation",
    error_code_prefix="KNOWLEDGE_REL",
)
async def delete_fact_relation(req: Request, body: DeleteRelationRequest):
    """
    Delete a relation between two facts.

    If relation_type is not specified, deletes ALL relations between the facts.
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    result = await kb.delete_fact_relation(
        source_fact_id=body.source_fact_id,
        target_fact_id=body.target_fact_id,
        relation_type=body.relation_type,
    )

    if not result.get("success"):
        raise HTTPException(
            status_code=400,
            detail=result.get("message", "Failed to delete relation"),
        )

    return result


@router.get("/fact/{fact_id}", response_model=KnowledgeRelationResultResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_fact_relations",
    error_code_prefix="KNOWLEDGE_REL",
)
async def get_fact_relations(
    req: Request,
    fact_id: str,
    direction: str = Query("both", description="Direction: 'outgoing', 'incoming', or 'both'"),
    relation_type: str | None = Query(None, description="Filter by relation type"),
    include_details: bool = Query(False, description="Include full fact content for related facts"),
):
    """
    Get all relations for a specific fact.

    Returns incoming and/or outgoing relations based on the direction parameter.
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    if direction not in _VALID_DIRECTIONS:
        raise HTTPException(
            status_code=400,
            detail="Direction must be 'outgoing', 'incoming', or 'both'",
        )

    result = await kb.get_fact_relations(
        fact_id=fact_id,
        direction=direction,
        relation_type=relation_type,
        include_fact_details=include_details,
    )

    if not result.get("success"):
        raise HTTPException(
            status_code=400,
            detail=result.get("message", "Failed to get relations"),
        )

    return result


@router.post("/traverse", response_model=KnowledgeRelationResultResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="traverse_relations",
    error_code_prefix="KNOWLEDGE_REL",
)
async def traverse_relations(req: Request, body: TraverseRequest):
    """
    Traverse the fact graph starting from a given fact.

    Performs a breadth-first traversal of related facts up to max_depth.
    Returns all reachable nodes and edges.
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    result = await kb.traverse_relations(
        start_fact_id=body.start_fact_id,
        max_depth=body.max_depth,
        relation_types=body.relation_types,
        include_fact_details=body.include_fact_details,
    )

    return _relation_result(result, "Failed to traverse relations")


@router.post("/hybrid-search", response_model=KnowledgeRelationResultResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="hybrid_search",
    error_code_prefix="KNOWLEDGE_REL",
)
async def hybrid_search(req: Request, body: HybridSearchRequest, current_user: dict = Depends(get_current_user)):
    """
    Perform hybrid search combining vector similarity and graph relations.

    This unifies the previously separate RAG and Graph search capabilities:
    1. Vector search finds semantically similar facts
    2. Graph expansion retrieves related facts via relations

    Results include both vector matches and graph-expanded facts.
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    result = await kb.hybrid_search(
        query=body.query,
        top_k=body.top_k,
        expand_relations=body.expand_relations,
        relation_depth=body.relation_depth,
        relation_types=body.relation_types,
    )

    if not result.get("success"):
        raise HTTPException(
            status_code=400,
            detail=result.get("message", "Hybrid search failed"),
        )

    matched, expanded = result.get("vector_results") or [], _graph_candidates(result)
    kept = {id(hit) for hit in await filter_for_caller([*matched, *expanded], kb, current_user)}  # #16654
    return {
        **result,
        "vector_results": [hit for hit in matched if id(hit) in kept],
        "graph_expanded": [wrapped["node"] for wrapped in expanded if id(wrapped) in kept],
    }


def _graph_candidates(result: dict) -> list:
    """The servable graph-expanded facts in the shape the read filter takes; each keeps its node.

    The matched facts were gated by the search; an expanded one is read from its hash, so it is gated here.
    """
    candidates = [
        {"id": node.get("id"), "metadata": parse_fact_metadata(node.get("id"), node.get("metadata")), "node": node}
        for node in result.get("graph_expanded") or []
    ]
    return servable(candidates, is_servable_unquarantined)


@router.get("/stats", response_model=KnowledgeRelationResultResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_relation_stats",
    error_code_prefix="KNOWLEDGE_REL",
)
async def get_relation_stats(req: Request):
    """
    Get statistics about fact relations in the knowledge base.

    Returns total relation count, relations by type, and available relation types.
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    if kb is None:
        raise HTTPException(status_code=503, detail="Knowledge base not available")

    result = await kb.get_relation_stats()

    if not result.get("success"):
        raise HTTPException(
            status_code=500,
            detail=result.get("message", "Failed to get relation stats"),
        )

    return result


@router.get("/types", response_model=KnowledgeRelationTypesResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_available_relation_types",
    error_code_prefix="KNOWLEDGE_REL",
)
async def get_available_relation_types(req: Request):
    """
    Get list of valid relation types.

    Use this to discover what relation types are supported.
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)

    # #13452: both branches read the same canonical vocabulary. The fallback
    # used to be a hand-maintained literal list that had already drifted from
    # the knowledge base's own set.
    relation_types = kb.RELATION_TYPES if kb is not None else KB_RELATION_TYPES

    return {
        "success": True,
        "relation_types": [
            {"name": rt, "description": f"{rt.replace('_', ' ').title()} relationship"} for rt in sorted(relation_types)
        ],
    }
