# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
ChromaDB REST API endpoints for frontend explorer UI.

Issue MVA-2046: Provides REST API to expose ChromaDB collections and documents.
Endpoints support listing collections, getting details, browsing documents,
and performing similarity searches.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.knowledge_chroma_empty import router as _empty_router
from api.knowledge_code_graph_cleanup import router as _code_graph_cleanup_router
from api.quarantine_read_audit import audit_admin_quarantine_read, quarantined_row_ids
from api.schemas_knowledge_chroma import (
    ChromaSearchRequest,
    ChromaSearchResponse,
    CollectionDetailResponse,
    CollectionListResponse,
    CollectionMetadata,
    CollectionProjectionRequest,
    CollectionProjectionResponse,
    DocumentListResponse,
    NeighbourListResponse,
    SearchResultItem,
)
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.error_utils import safe_http_detail
from autobot_shared.logging_manager import get_logger
from knowledge.own_store import OWN_STORE_UNAVAILABLE, OwnStoreUnavailable, explorer_view
from knowledge.vector_view import map_collection, nearest_rows
from knowledge_factory import get_or_create_knowledge_base
from utils.async_chromadb_client import get_async_chromadb_client
from utils.catalog_http_exceptions import raise_service_unavailable

logger = get_logger(__name__)

# Prefix must NOT include "/api" — the app factory prepends it (#9864:
# the old "/api/knowledge/chroma" prefix served /api/api/knowledge/chroma/*,
# 404ing every ChromaDBExplorer call).
router = APIRouter(
    prefix="/knowledge/chroma",
    tags=["knowledge-chroma", "chroma"],
)
router.include_router(_empty_router)
router.include_router(_code_graph_cleanup_router)

# Substrings ChromaDB uses to signal a genuinely missing collection, across
# versions (ValueError "does not exist" in <1.0, NotFoundError "not found" in
# 1.x). Detecting by message keeps a real internal error from being mislabeled
# as a 404 and vice versa.
_NOT_FOUND_MARKERS = ("does not exist", "not found", "not exist")


def _is_collection_not_found(exc: Exception) -> bool:
    """True when the exception indicates the collection genuinely doesn't exist."""
    return any(marker in str(exc).lower() for marker in _NOT_FOUND_MARKERS)


async def _explorer_client():
    """The default store, plus the knowledge base's own store when that is a separate one (#23775)."""
    return await explorer_view(await get_async_chromadb_client())


def _store_note(client) -> str | None:
    """The response ``error`` of a partial read: set when the knowledge base's own store was not readable."""
    return OWN_STORE_UNAVAILABLE if getattr(client, "own_unavailable", False) is True else None


# ============================================================================
# Endpoints
# ============================================================================


@router.get("/collections", response_model=CollectionListResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_chroma_collections",
    error_code_prefix="CHROMA",
)
async def list_collections(
    _: bool = Depends(check_admin_permission),
) -> CollectionListResponse:
    """
    List all ChromaDB collections with metadata.

    Returns collection names, document counts, and metadata for all collections
    in the ChromaDB instance.

    Args:
        _: Admin permission check -- the raw explorer bypasses fact visibility (#16666)

    Returns:
        CollectionListResponse with list of collections and their metadata

    Raises:
        HTTPException: 500 if ChromaDB connection fails
    """
    try:
        client = await _explorer_client()
        collection_names = await client.list_collections()

        collections_data = []
        for name in collection_names:
            try:
                collection = await client.get_collection(name)
                count = await collection.count()
                collections_data.append(
                    CollectionMetadata(
                        name=name,
                        count=count,
                        metadata=collection.metadata,
                    )
                )
            except Exception as e:
                logger.warning(f"Failed to get metadata for collection {name}: {e}")
                # Include collection with partial data
                collections_data.append(CollectionMetadata(name=name, count=0, metadata=None))

        return CollectionListResponse(success=True, data=collections_data, error=_store_note(client))

    except Exception as e:
        logger.error(f"Failed to list ChromaDB collections: {e}")
        raise HTTPException(
            status_code=500,
            detail=safe_http_detail(e, "ChromaDB connection error"),
        )


@router.get("/collections/{name}", response_model=CollectionDetailResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_chroma_collection",
    error_code_prefix="CHROMA",
)
async def get_collection_detail(
    name: str,
    _: bool = Depends(check_admin_permission),
) -> CollectionDetailResponse:
    """
    Get detailed metadata for a specific collection.

    Args:
        name: Collection name
        _: Admin permission check -- the raw explorer bypasses fact visibility (#16666)

    Returns:
        CollectionDetailResponse with collection metadata

    Raises:
        HTTPException: 404 if collection not found, 500 on connection error
    """
    try:
        client = await _explorer_client()
        collection = await client.get_collection(name)
        count = await collection.count()

        return CollectionDetailResponse(
            success=True,
            data=CollectionMetadata(
                name=name,
                count=count,
                metadata=collection.metadata,
            ),
            error=_store_note(client),
        )

    except OwnStoreUnavailable:
        raise_service_unavailable(context=OWN_STORE_UNAVAILABLE)
    except Exception as e:
        if _is_collection_not_found(e):
            logger.warning(f"Collection not found: {name}")
            raise HTTPException(
                status_code=404,
                detail=f"Collection '{name}' not found",
            )
        logger.error(f"Failed to get collection {name}: {e}")
        raise HTTPException(
            status_code=500,
            detail=safe_http_detail(e, "ChromaDB error"),
        )


@router.get("/collections/{name}/documents", response_model=DocumentListResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_chroma_documents",
    error_code_prefix="CHROMA",
)
async def list_documents(
    name: str,
    request: Request,
    limit: int = Query(100, ge=1, le=1000, description="Maximum results to return"),
    offset: int = Query(0, ge=0, description="Number of results to skip"),
    _: bool = Depends(check_admin_permission),
) -> DocumentListResponse:
    """
    List documents in a collection with pagination.

    Args:
        name: Collection name
        limit: Maximum number of documents to return (1-1000)
        offset: Number of documents to skip for pagination
        _: Admin permission check -- the raw explorer bypasses fact visibility (#16666)

    Returns:
        DocumentListResponse with document data (ids, documents, metadatas, embeddings)

    Raises:
        HTTPException: 404 if collection not found, 500 on error
    """
    try:
        client = await _explorer_client()
        collection = await client.get_collection(name)

        # Get documents with pagination
        results = await collection.get(
            limit=limit,
            offset=offset,
            include=["documents", "metadatas", "embeddings"],
        )

        # Add embedding dimensionality info.
        # ChromaDB 1.x returns embeddings as a numpy ndarray; bare truthiness
        # (`if results.get("embeddings")`) raises "truth value of an array is
        # ambiguous" — use `is not None` + len() which is numpy-safe.
        embedding_dim = None
        embeddings = results.get("embeddings")
        if embeddings is not None and len(embeddings) > 0:
            embedding_dim = len(embeddings[0])

        # Get total count
        total = await collection.count()

        # #19163: admins may see research-quarantined rows, but audited and labelled.
        ids = results.get("ids", [])
        metadatas = results.get("metadatas", [])
        quarantined = quarantined_row_ids(ids, metadatas or [])
        if quarantined:
            await audit_admin_quarantine_read(request, f"chroma.list_documents:{name}", quarantined)

        return DocumentListResponse(
            success=True,
            data={
                "ids": ids,
                "documents": results.get("documents", []),
                "metadatas": metadatas,
                "embedding_dim": embedding_dim,
                "quarantined_ids": quarantined,
            },
            total=total,
            error=_store_note(client),
        )

    except HTTPException:
        raise
    except OwnStoreUnavailable:
        raise_service_unavailable(context=OWN_STORE_UNAVAILABLE)
    except Exception as e:
        # ChromaDB signals a genuinely missing collection differently across
        # versions (ValueError in <1.0, NotFoundError in 1.x) — detect by
        # message so a real internal error isn't mislabeled as 404 and vice versa.
        if _is_collection_not_found(e):
            logger.warning(f"Collection not found: {name}")
            raise HTTPException(
                status_code=404,
                detail=f"Collection '{name}' not found",
            )
        logger.error(f"Failed to list documents in collection {name}: {e}")
        raise HTTPException(
            status_code=500,
            detail=safe_http_detail(e, "ChromaDB error"),
        )


@router.post("/collections/{name}/search", response_model=ChromaSearchResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="search_chroma_collection",
    error_code_prefix="CHROMA",
)
async def search_collection(
    name: str,
    request: ChromaSearchRequest,
    http_request: Request,
    _: bool = Depends(check_admin_permission),
) -> ChromaSearchResponse:
    """
    Perform similarity search on a collection using query text.

    Uses the collection's embedding function to convert query text to vectors
    and performs similarity search.

    Args:
        name: Collection name
        request: Search parameters (query, n_results, where filter)
        _: Admin permission check -- the raw explorer bypasses fact visibility (#16666)

    Returns:
        ChromaSearchResponse with matching documents and similarity scores

    Raises:
        HTTPException: 400 for invalid parameters, 404 if collection not found,
                      500 on search error
    """
    try:
        if not request.query or not request.query.strip():
            raise HTTPException(
                status_code=400,
                detail="Query text cannot be empty",
            )

        client = await _explorer_client()
        collection = await client.get_collection(name)

        # Perform search using query_texts (ChromaDB will handle embedding)
        results = await collection.query(
            query_texts=[request.query],
            n_results=request.n_results,
            where=request.where,
            include=["documents", "metadatas", "distances"],
        )

        # Format results into flat list (query returns nested lists)
        search_results = []
        if results.get("ids") and len(results["ids"]) > 0:
            ids = results["ids"][0]
            documents = results.get("documents", [[]])[0]
            metadatas = results.get("metadatas", [[]])[0]
            distances = results.get("distances", [[]])[0]

            quarantined = set(quarantined_row_ids(ids, metadatas))
            for i, doc_id in enumerate(ids):
                search_results.append(
                    SearchResultItem(
                        id=doc_id,
                        document=documents[i] if i < len(documents) else None,
                        metadata=metadatas[i] if i < len(metadatas) else None,
                        distance=distances[i] if i < len(distances) else None,
                        quarantined=doc_id in quarantined,
                    )
                )
            if quarantined:
                await audit_admin_quarantine_read(http_request, f"chroma.search_collection:{name}", sorted(quarantined))

        return ChromaSearchResponse(
            success=True,
            data=search_results,
            query=request.query,
            error=_store_note(client),
        )

    except HTTPException:
        raise
    except OwnStoreUnavailable:
        raise_service_unavailable(context=OWN_STORE_UNAVAILABLE)
    except Exception as e:
        if _is_collection_not_found(e):
            logger.warning(f"Collection not found: {name}")
            raise HTTPException(
                status_code=404,
                detail=f"Collection '{name}' not found",
            )
        logger.error(f"Search failed in collection {name}: {e}")
        raise HTTPException(
            status_code=500,
            detail=safe_http_detail(e, "ChromaDB search error"),
        )


async def _vector_context(name: str, request: Request) -> tuple:
    """The client, the collection and the knowledge base whose ownership rule decides what is read."""
    kb = await get_or_create_knowledge_base(request.app, force_refresh=False)
    if kb is None:
        raise_service_unavailable(context="Knowledge base not available")
    client = await _explorer_client()
    try:
        return client, await client.get_collection(name), kb
    except OwnStoreUnavailable:
        raise_service_unavailable(context=OWN_STORE_UNAVAILABLE)
    except Exception as e:
        if _is_collection_not_found(e):
            raise HTTPException(status_code=404, detail=f"Collection '{name}' not found")
        logger.error("Failed to open collection %s: %s", name, e)
        raise HTTPException(status_code=500, detail=safe_http_detail(e, "ChromaDB error"))


@router.post("/collections/{name}/projection", response_model=CollectionProjectionResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="project_chroma_collection",
    error_code_prefix="CHROMA",
)
async def project_chroma_collection(
    name: str,
    body: CollectionProjectionRequest,
    request: Request,
    _: bool = Depends(check_admin_permission),
    current_user: dict = Depends(get_current_user),
) -> CollectionProjectionResponse:
    """Two-dimensional coordinates for a capped sample of a collection (#17570). Reads only."""
    client, collection, kb = await _vector_context(name, request)
    found = await map_collection(collection, body.method, kb, current_user)
    return CollectionProjectionResponse(**found, error=_store_note(client))


@router.get("/collections/{name}/documents/{doc_id:path}/neighbours", response_model=NeighbourListResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_chroma_neighbours",
    error_code_prefix="CHROMA",
)
async def list_chroma_neighbours(
    name: str,
    doc_id: str,
    request: Request,
    k: int = Query(10, ge=1, le=50, description="Neighbours to return"),
    _: bool = Depends(check_admin_permission),
    current_user: dict = Depends(get_current_user),
) -> NeighbourListResponse:
    """The nearest rows to one row, with distances, closest first (#17570). Reads only."""
    client, collection, kb = await _vector_context(name, request)
    nearest = await nearest_rows(collection, doc_id, k, kb, current_user)
    if nearest is None:  # absent, quarantined and not the caller's to read get one answer (#18220)
        raise HTTPException(status_code=404, detail="Document not found")
    return NeighbourListResponse(id=doc_id, neighbours=nearest, error=_store_note(client))
