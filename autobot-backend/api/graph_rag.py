#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Graph-RAG API Endpoints

Provides REST API for graph-aware RAG retrieval combining semantic search
with knowledge graph relationships.

Architecture:
- Reuses existing RAGService and AutoBotMemoryGraph
- Dependency injection for testability
- Comprehensive error handling
- Request/response validation with Pydantic
- Performance metrics tracking

Endpoints:
- POST /graph-rag/search - Graph-aware search
- POST /graph-rag/path - Shortest relationship path between two entities (#13474)
- GET /graph-rag/health - Service health check
- GET /graph-rag/metrics - Performance metrics
"""

import asyncio
from typing import Callable, Dict, List

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_common import DataResponse
from api.schemas_knowledge import (
    GraphRAGHealthResponse,
    GraphRagMetricsData,
    GraphRAGPathRequest,
    GraphRAGPathResponse,
    GraphRAGSearchRequest,
    GraphRAGSearchResponse,
)
from api.system_health import register_app_state_probe
from api.user_management.dependencies import get_db_session, get_tenant_context
from auth_middleware import get_current_user
from autobot_memory_graph.owner_scope import OwnerScope, OwnerScopeRequired
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.scoping import Principal
from autobot_shared.time_utils import utc_timestamp
from autobot_shared.user_management.base_service import TenantContext
from knowledge.root_read import is_superadmin_user
from knowledge.search_filters import kb_principal_from_tenant
from services.graph_rag_service import GraphRAGService
from type_defs.common import Metadata
from utils.request_utils import generate_request_id

# ====================================================================
# Router Configuration
# ====================================================================

router = APIRouter(tags=["graph-rag"])
logger = get_logger(__name__)

# ====================================================================
# Request/Response Models
# ====================================================================


# ====================================================================
# Dependency Injection
# ====================================================================


def get_graph_rag_service(request: Request) -> GraphRAGService:
    """
    Get GraphRAGService instance from app state.

    This dependency provides the initialized GraphRAGService for API endpoints.
    It's initialized in the application lifespan and stored in app state.

    Args:
        request: FastAPI request object

    Returns:
        GraphRAGService: Initialized service instance

    Raises:
        HTTPException: If service is not available or not initialized
    """
    # Try to get service from app state
    service = getattr(request.app.state, "graph_rag_service", None)

    if service is None:
        logger.error("GraphRAGService not initialized in app state")
        raise HTTPException(
            status_code=503,
            detail="Graph-RAG service not available. Service initialization required.",
        )

    return service


# ====================================================================
# API Endpoints
# ====================================================================


def _serialize_search_results(results) -> List[Metadata]:
    """
    Convert search results to serializable format.

    Issue #398: Extracted from graph_rag_search to reduce method length.
    """
    return [
        {
            "content": r.content,
            "metadata": r.metadata,
            "semantic_score": r.semantic_score,
            "keyword_score": r.keyword_score,
            "hybrid_score": r.hybrid_score,
            "relevance_rank": r.relevance_rank,
            "source_path": r.source_path,
        }
        for r in results
    ]


def _probe_component(name: str, check: Callable[[], bool]) -> str:
    """Run a single component readiness probe, never raising.

    A health probe must degrade gracefully (#12316): any exception is logged
    and reported as ``"unavailable"`` rather than propagated as a 500.
    """
    try:
        return "healthy" if check() else "unavailable"
    except Exception:  # noqa: BLE001 — a health probe must never raise
        logger.warning("Graph-RAG health probe failed for %s", name, exc_info=True)
        return "unavailable"


def _check_component_health(service: GraphRAGService) -> Dict[str, str]:
    """
    Check health status of service components.

    Issue #398: Extracted from graph_rag_health to reduce method length.
    Issue #12316: each probe is guarded so a missing/failing dependency yields
    ``"unavailable"`` instead of raising (memory_graph readiness lives on the
    public ``AutoBotMemoryGraph.initialized`` property).
    """
    return {
        "graph_rag_service": "healthy",
        "rag_service": _probe_component("rag_service", lambda: bool(service.rag)),
        "memory_graph": _probe_component("memory_graph", lambda: bool(service.graph) and service.graph.initialized),
    }


def _determine_overall_status(components: Dict[str, str]) -> str:
    """
    Determine overall health status from component statuses.

    Issue #398: Extracted from graph_rag_health to reduce method length.
    """
    if all(status == "healthy" for status in components.values()):
        return "healthy"
    elif any(status == "unavailable" for status in components.values()):
        return "degraded"
    return "unhealthy"


async def _principal_then_release(tenant: TenantContext, session: AsyncSession, is_superadmin: bool) -> Principal:
    """Resolve the KB principal, then hand the pooled connection back before any slow work (#22482).

    The request-scoped session is only needed for the team-membership lookup. A superadmin root read
    then waits on its durable audit insert (bounded by ``AUDIT_DURABLE_TIMEOUT_SECONDS``); closing the
    session here keeps that wait from holding a pooled connection. The dependency's own commit and
    close at response time are no-ops on the closed session.

    The session is closed here, not scoped to a short-lived one, because ``get_tenant_context`` depends
    on the same per-request-cached ``get_db_session``: dropping this route's ``Depends`` would still
    hold the session until the response. The dependency's teardown commit on the closed session checks
    out no connection.
    """
    try:
        return await kb_principal_from_tenant(tenant, session, is_superadmin=is_superadmin)
    finally:
        await session.close()


@router.post("/search", response_model=GraphRAGSearchResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="graph_rag_search",
    error_code_prefix="GRAPH_RAG",
)
async def graph_rag_search(
    search_request: GraphRAGSearchRequest = Body(...),
    service: GraphRAGService = Depends(get_graph_rag_service),
    tenant: TenantContext = Depends(get_tenant_context),
    session: AsyncSession = Depends(get_db_session),
    current_user: dict = Depends(get_current_user),
) -> JSONResponse:
    """
    Perform graph-aware RAG search combining semantic search with graph traversal.

    Issue #398: Refactored with extracted serialization helper.
    Issue #744: Requires authenticated user.
    """
    request_id = generate_request_id()
    owner = _owner_scope(tenant)  # outside the try: a 403 must not become a 500 (#18825)
    # #16664, #19007: what the caller may read; #19860: the superadmin from the verified role claim only
    principal = await _principal_then_release(tenant, session, is_superadmin_user(current_user))

    try:
        logger.info(
            f"[{request_id}] Graph-RAG search: '{search_request.query[:50]}...' "
            f"(start_entity={search_request.start_entity}, max_depth={search_request.max_depth})"
        )

        results, metrics = await service.graph_aware_search(
            query=search_request.query,
            start_entity=search_request.start_entity,
            max_depth=search_request.max_depth,
            max_results=search_request.max_results,
            enable_reranking=search_request.enable_reranking,
            timeout=search_request.timeout,
            principal=principal,
            owner=owner,
        )

        results_data = _serialize_search_results(results)
        metrics_data = metrics.to_response_dict()

        logger.info(
            f"[{request_id}] Graph-RAG search complete: " f"{len(results)} results in {metrics.total_time:.3f}s"
        )

        return JSONResponse(
            status_code=200,
            content={
                "success": True,
                "results": results_data,
                "metrics": metrics_data,
                "request_id": request_id,
            },
            media_type="application/json; charset=utf-8",
        )

    except ValueError as e:
        logger.warning("[%s] Validation error: %s", request_id, e)
        raise fixed_refusal(400)

    except Exception as e:
        logger.error("[%s] Graph-RAG search failed: %s", request_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Graph-RAG search failed")


@router.post("/path", response_model=GraphRAGPathResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="graph_rag_path",
    error_code_prefix="GRAPH_RAG",
)
async def graph_rag_path(
    path_request: GraphRAGPathRequest = Body(...),
    service: GraphRAGService = Depends(get_graph_rag_service),
    tenant: TenantContext = Depends(get_tenant_context),
) -> JSONResponse:
    """
    Return the shortest relationship path between two memory-graph entities.

    Issue #13474: gives the memory graph's shortest-path traversal a production
    caller. ``/search`` expands a neighbourhood — it answers "what relates to X";
    this answers "how does X reach Y".

    An unresolvable entity name is a 404 (the caller referenced something that
    does not exist); "these two exist but are not connected" is a 200 with
    ``found: false``, because that is a valid answer, not a failure.

    Issue #744: Requires authenticated user.
    """
    request_id = generate_request_id()
    owner = _owner_scope(tenant)  # outside the try: a 403 must not become a 500 (#18825)

    try:
        result = await service.find_connection_path(
            from_entity=path_request.from_entity,
            to_entity=path_request.to_entity,
            relation=path_request.relation,
            max_depth=path_request.max_depth,
            direction=path_request.direction,
            timeout=path_request.timeout,
            owner=owner,
        )
    except asyncio.TimeoutError:
        logger.warning("[%s] Graph-RAG path timed out after %ss", request_id, path_request.timeout)
        raise HTTPException(status_code=504, detail="Graph-RAG path traversal timed out")
    except Exception as e:
        # Generic detail on purpose: with_error_handling would otherwise return
        # the raw exception type and message to the client (#13740), which for a
        # Redis failure means an internal host and port. /search guards the same
        # way ten lines above.
        logger.error("[%s] Graph-RAG path failed: %s", request_id, e, exc_info=True)
        raise HTTPException(status_code=500, detail="Graph-RAG path traversal failed")

    if result.get("reason") == "entity_not_found":
        logger.info("[%s] Graph-RAG path: unresolved entities %s", request_id, result.get("missing_entities"))
        raise HTTPException(
            status_code=404,
            detail={"error": "entity_not_found", "missing_entities": result.get("missing_entities", [])},
        )

    logger.info(
        "[%s] Graph-RAG path complete: found=%s hops=%s",
        request_id,
        result.get("found"),
        result.get("hops"),
    )

    return JSONResponse(
        status_code=200,
        content={"success": True, "request_id": request_id, **result},
        media_type="application/json; charset=utf-8",
    )


register_app_state_probe("graph_rag", "graph_rag_service")


@router.get("/health", response_model=GraphRAGHealthResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="graph_rag_health",
    error_code_prefix="GRAPH_RAG",
)
async def graph_rag_health(
    service: GraphRAGService = Depends(get_graph_rag_service),
    current_user: dict = Depends(get_current_user),
) -> JSONResponse:
    """
    Check Graph-RAG service health (#10011: route declared in docstring but missing).

    Reuses _check_component_health / _determine_overall_status helpers.
    Issue #744: Requires authenticated user.
    """
    components = _check_component_health(service)
    overall_status = _determine_overall_status(components)

    return JSONResponse(
        status_code=200 if overall_status == "healthy" else 503,
        content={
            "status": overall_status,
            "components": components,
            "timestamp": utc_timestamp(),
        },
        media_type="application/json; charset=utf-8",
    )


@router.get("/metrics", response_model=DataResponse[GraphRagMetricsData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="graph_rag_metrics",
    error_code_prefix="GRAPH_RAG",
)
async def graph_rag_metrics(
    service: GraphRAGService = Depends(get_graph_rag_service),
    current_user: dict = Depends(get_current_user),
) -> JSONResponse:
    """
    Get Graph-RAG service performance metrics.

    Returns detailed metrics about service configuration and performance.

    Issue #744: Requires authenticated user.

    Returns:
        JSONResponse with service metrics

    Example Response (numbers illustrative; live values are RAGConfig.graph_weight,
    timeout_seconds and graph_timeout_seconds):
        ```json
        {
            "service": "GraphRAGService",
            "graph_weight": 0.5,
            "entity_extraction_enabled": true,
            "rag_service": {
                "enable_advanced_rag": true,
                "timeout_seconds": 20.0
            },
            "graph_timeout_seconds": 15.0,
            "graph_initialized": true
        }
        ```
    """
    try:
        metrics = await service.get_metrics()

        return JSONResponse(
            status_code=200,
            content=metrics,
            media_type="application/json; charset=utf-8",
        )

    except Exception as e:
        logger.error("Metrics retrieval failed: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to retrieve metrics")


# ====================================================================
# Issue #9018 Phase 2: KB-explorer collection graph endpoint (read-only)
# ====================================================================


def _owner_scope(tenant: TenantContext) -> OwnerScope:
    """The caller's memory-graph scope; a context with no user is refused (403), never unscoped. #18825.

    ADMIN RULE: ``is_platform_admin`` is deliberately ignored. An admin reads exactly what their own
    scope reads -- the safe default -- and there is no cross-user path through these routes. A
    cross-user read would need its own explicit, audited entry point that passes
    ``UNSCOPED_ALL_USERS``; none exists here.
    """
    try:
        return OwnerScope.from_tenant(tenant)
    except OwnerScopeRequired:
        raise HTTPException(status_code=403, detail="Authenticated user required")


def _serialize_graph_nodes(entities: List[Metadata]) -> List[Metadata]:
    """Convert graph entities to explorer node dicts. Read-only; #9018 Phase 2."""
    return [
        {
            "id": e.get("id"),
            "name": e.get("name"),
            "type": e.get("type"),
            "observations": e.get("observations", []),
        }
        for e in entities
        if e.get("id")
    ]


async def _collect_collection_edges(service: GraphRAGService, node_ids: List[str], owner: OwnerScope) -> List[Metadata]:
    """Gather outgoing relations for the given node ids, deduped. #9018 Phase 2.

    #18825: ``get_relations`` takes the owner and drops an edge whose target the caller may not
    read, so neither the target's id nor the relation type to it leaves the owner's scope.
    """
    candidates: List[Metadata] = []
    seen: set = set()
    for entity_id in node_ids:
        relations = await service.graph.get_relations(entity_id=entity_id, direction="outgoing", owner=owner)
        for rel in relations.get("relations", []):
            key = (rel.get("from"), rel.get("to"), rel.get("type"))
            if key in seen:
                continue
            seen.add(key)
            candidates.append(rel)
    return candidates


@router.get("/collections/{collection_id}/graph")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="collection_graph",
    error_code_prefix="GRAPH_RAG",
)
async def collection_graph(
    collection_id: str,
    service: GraphRAGService = Depends(get_graph_rag_service),
    tenant: TenantContext = Depends(get_tenant_context),
) -> JSONResponse:
    """Return a collection's knowledge-graph subgraph (nodes + edges).

    Issue #9018 Phase 2 — read-only KB-explorer view. Reuses AutoBotMemoryGraph
    query methods (no graph mutation). #10234: returns a plain dict via
    JSONResponse (no response_model=Dict .model_dump footgun).
    Issue #744: requires an authenticated user.
    """
    request_id = generate_request_id()
    logger.info("[%s] Collection graph request: collection_id=%s", request_id, collection_id)

    owner = _owner_scope(tenant)
    entities = await service.graph.search_entities(query=collection_id, tags=[collection_id], limit=500, owner=owner)
    nodes = _serialize_graph_nodes(entities)
    edges = await _collect_collection_edges(service, [n["id"] for n in nodes], owner)

    return JSONResponse(
        status_code=200,
        content={
            "collection_id": collection_id,
            "nodes": nodes,
            "edges": edges,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "request_id": request_id,
        },
        media_type="application/json; charset=utf-8",
    )
