# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Knowledge Graph Pipeline API Routes.

Issue #759: ECL Pipeline endpoints for entity extraction, temporal events,
hierarchical summarization, and document processing.
"""

import re
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.schemas_knowledge import (
    KnowledgeGraphDocumentOverviewResponse,
    KnowledgeGraphDrillDownResponse,
    KnowledgeGraphEntitiesResponse,
    KnowledgeGraphEntityRelationshipsResponse,
    KnowledgeGraphEventsResponse,
    KnowledgeGraphEventTimelineResponse,
    KnowledgeGraphSummariesResponse,
    PipelineRunRequest,
    PipelineRunResponse,
)
from auth_middleware import get_current_user
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.ssot_constants import QueryDefaults
from knowledge.change_events import note_unlisted_change
from knowledge.search_filters import authorize_fact_write, caller_reader
from knowledge.summary_visibility import document_is_visible, visible_entities, visible_events, visible_summaries
from knowledge_factory import get_or_create_knowledge_base

logger = get_logger(__name__)

router = APIRouter()

_SAFE_NAME_RE = re.compile(r"^[\w .'-]{1,200}$")


# --- Request/Response Models ---


# --- Pipeline Endpoints ---


@router.post("/pipeline/run", response_model=PipelineRunResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="run_pipeline",
    error_code_prefix="KNOWLEDGE_GRAPH_ROUTES",
)
async def run_pipeline(
    request: PipelineRunRequest,
    http_request: Request,
    current_user: dict = Depends(get_current_user),
):
    """Run the Extract-Cognify-Load pipeline on a document."""
    # #18184: the pipeline runs on the document's text and writes graph records, so it needs fact write permission.
    try:
        try:
            document_uuid = UUID(request.document_id)
        except ValueError:
            raise HTTPException(status_code=422, detail="document_id must be a UUID")
        kb = await get_or_create_knowledge_base(http_request.app, force_refresh=False)
        document_id = str(document_uuid)  # canonical form: UUID() also accepts upper-case and un-hyphenated input
        fact = await authorize_fact_write(kb, document_id, current_user)
        text = fact.get("content") or ""
        if not text.strip():
            raise HTTPException(status_code=404, detail="Document has no text")

        from knowledge.pipeline.base import PipelineContext
        from knowledge.pipeline.config import get_default_pipeline_config, load_pipeline_config
        from knowledge.pipeline.loaders.chromadb_loader import SUMMARY_COLLECTION_KEY
        from knowledge.pipeline.runner import PipelineRunner

        if request.config:
            config = load_pipeline_config(request.config)
        else:
            config = get_default_pipeline_config()

        runner = PipelineRunner(config)
        context = PipelineContext()
        context.document_id = document_uuid
        context.metadata["document_id"] = document_id
        # #19163: summaries of a quarantined fact inherit its collection marker, so summary search withholds them.
        source_collection = (fact.get("metadata") or {}).get("collection")
        if source_collection:
            context.metadata[SUMMARY_COLLECTION_KEY] = source_collection

        result = await runner.run(text, context)
        note_unlisted_change()  # open graph views read again (#23560, #17612)

        return PipelineRunResponse(
            document_id=document_id,
            entities_count=result.entities_count,
            relationships_count=result.relationships_count,
            events_count=result.events_count,
            summaries_count=result.summaries_count,
            chunks_count=result.chunks_count,
            stages_completed=result.stages_completed,
            errors=result.errors,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Pipeline execution failed: %s", e)
        raise HTTPException(
            status_code=500,
            detail="Pipeline execution failed",
        )


# --- Entity Endpoints ---


@router.get("/entities", response_model=KnowledgeGraphEntitiesResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_entities",
    error_code_prefix="KNOWLEDGE_GRAPH_ROUTES",
)
async def list_entities(
    entity_type: str | None = Query(None),
    query: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    """List extracted entities with optional filters."""
    reader = caller_reader(current_user)  # 401 before the try below swallows it
    try:
        from autobot_shared.redis_client import get_async_redis_client

        redis_client = await get_async_redis_client(database="knowledge")
        found = await _list_entities_from_redis(redis_client, entity_type, query, _fetch_limit(limit))
        entities = await _visible_entity_page(found, reader, limit)
        return {"entities": entities, "total": len(entities)}

    except Exception as e:
        logger.error("Entity listing failed: %s", e)
        raise HTTPException(status_code=500, detail="Entity listing failed")


@router.get("/entities/{entity_id}/relationships", response_model=KnowledgeGraphEntityRelationshipsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_entity_relationships",
    error_code_prefix="KNOWLEDGE_GRAPH_ROUTES",
)
async def get_entity_relationships(
    entity_id: str,
    relationship_type: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    """Get relationships for a specific entity."""
    reader = caller_reader(current_user)  # 401 before the try below swallows it
    try:
        from autobot_shared.redis_client import get_async_redis_client

        redis_client = await get_async_redis_client(database="knowledge")
        found = await _get_relationships_from_redis(redis_client, entity_id, relationship_type, _fetch_limit(limit))
        relationships = (await _readable_relationships(redis_client, found, reader))[:limit]
        return {
            "entity_id": entity_id,
            "relationships": relationships,
            "total": len(relationships),
        }

    except Exception as e:
        logger.error("Relationship fetch failed for %s: %s", entity_id, e)
        raise HTTPException(status_code=500, detail="Relationship fetch failed")


# --- Temporal Event Endpoints ---


#: Events fetched per requested event, so the visibility pass still fills a page; bounded by EVENT_FETCH_CAP.
EVENT_OVERFETCH_FACTOR = env_int_clamped("AUTOBOT_KB_EVENT_OVERFETCH_FACTOR", 5, min_v=1)
EVENT_FETCH_CAP = env_int_clamped("AUTOBOT_KB_EVENT_FETCH_CAP", 2500, min_v=1)


async def _visible_page(events: list, reader, limit: int) -> list:
    """The first *limit* of *events* the reader may read (#16665)."""
    from knowledge import get_knowledge_base

    return (await visible_events(events, await get_knowledge_base(), reader))[:limit]


async def _visible_entity_page(entities: list, reader, limit: int) -> list:
    """The first *limit* of *entities* the reader may read (#16654)."""
    from knowledge import get_knowledge_base

    return (await visible_entities(entities, await get_knowledge_base(), reader))[:limit]


async def _readable_relationships(redis_client, relationships: list, reader) -> list:
    """*relationships* whose two end entities the reader may read (#16654)."""
    names = ("source_entity_id", "target_entity_id")
    ends = sorted({str(rel[name]) for rel in relationships for name in names if rel.get(name)})
    async with redis_client.pipeline(transaction=False) as pipe:  # one round trip for every end entity
        for end in ends:
            pipe.json().get(f"entity:{end}")
        entities = await pipe.execute()
    shown = await _visible_entity_page([e for e in entities if e], reader, len(ends))
    seen = {str(entity.get("id")) for entity in shown}
    return [rel for rel in relationships if all(str(rel.get(name)) in seen for name in names)]


def _fetch_limit(limit: int) -> int:
    return min(limit * EVENT_OVERFETCH_FACTOR, max(limit, EVENT_FETCH_CAP))


def _event_window(start_date: str | None, end_date: str | None):
    """The (start, end) datetimes of an event search; open-ended sides default to the beginning and to now."""
    from datetime import datetime, timezone

    from autobot_shared.time_utils import parse_utc_iso

    start = parse_utc_iso(start_date) if start_date else datetime.min.replace(tzinfo=timezone.utc)
    return start, parse_utc_iso(end_date) if end_date else datetime.now(tz=timezone.utc)


@router.get("/events", response_model=KnowledgeGraphEventsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="search_events",
    error_code_prefix="KNOWLEDGE_GRAPH_ROUTES",
)
async def search_events(
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    event_types: str | None = Query(None, description="Comma-separated event types"),
    entity_name: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    current_user: dict = Depends(get_current_user),
):
    """Search temporal events with filters; only events of documents the caller may read (#16665)."""
    reader = caller_reader(current_user)  # 401 before the try below swallows it
    try:
        from autobot_shared.redis_client import get_async_redis_client
        from knowledge.temporal_search import TemporalSearchService

        redis_client = await get_async_redis_client(database="knowledge")
        temporal_svc = TemporalSearchService(redis_client)

        start, end = _event_window(start_date, end_date)
        types_list = [t.strip() for t in event_types.split(",")] if event_types else None

        events = await temporal_svc.search_events_in_range(
            start_date=start,
            end_date=end,
            event_types=types_list,
            limit=_fetch_limit(limit),
        )
        events = await _visible_page(events, reader, limit)
        return {"events": events, "total": len(events)}

    except HTTPException:
        raise  # a 401/503 from the visibility pass is the answer, not a 500
    except Exception as e:
        logger.error("Event search failed: %s", e)
        raise HTTPException(status_code=500, detail="Event search failed")


@router.get("/events/{entity_name}/timeline", response_model=KnowledgeGraphEventTimelineResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_event_timeline",
    error_code_prefix="KNOWLEDGE_GRAPH_ROUTES",
)
async def get_event_timeline(
    entity_name: str,
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    """Chronological timeline of events for an entity; only events of documents the caller may read (#16665)."""
    reader = caller_reader(current_user)  # 401 before the try below swallows it
    if not _SAFE_NAME_RE.match(entity_name):
        raise HTTPException(status_code=400, detail="Invalid entity name")
    try:
        from autobot_shared.redis_client import get_async_redis_client
        from knowledge.temporal_search import TemporalSearchService

        redis_client = await get_async_redis_client(database="knowledge")
        temporal_svc = TemporalSearchService(redis_client)

        events = await temporal_svc.get_event_timeline(entity_name=entity_name, limit=_fetch_limit(limit))
        events = await _visible_page(events, reader, limit)
        return {
            "entity_name": entity_name,
            "events": events,
            "total": len(events),
        }

    except HTTPException:
        raise  # a 401/503 from the visibility pass is the answer, not a 500
    except Exception as e:
        logger.error("Timeline fetch failed for %s: %s", entity_name, e)
        raise HTTPException(status_code=500, detail="Timeline fetch failed")


# --- Summary Endpoints ---


@router.get("/summaries/search", response_model=KnowledgeGraphSummariesResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="search_summaries",
    error_code_prefix="KNOWLEDGE_GRAPH_ROUTES",
)
async def search_summaries(
    query: str = Query(..., description="Search query"),
    level: str | None = Query(
        None,
        description="Filter by level: chunk, section, document",
    ),
    top_k: int = Query(QueryDefaults.DEFAULT_TOP_K, ge=1, le=50),
    current_user: dict = Depends(get_current_user),
):
    """Vector search on summary embeddings; only summaries of facts the caller may read (#16665)."""
    reader = caller_reader(current_user)  # 401 before the try below swallows it
    try:
        from knowledge import get_knowledge_base
        from knowledge.backends import get_async_default_client
        from knowledge.summary_search import SummarySearchService

        chromadb_client = await get_async_default_client()
        summary_svc = SummarySearchService(chromadb_client)

        summaries = await summary_svc.search_summaries(query=query, level=level, top_k=top_k)
        summaries = await visible_summaries(summaries, await get_knowledge_base(), reader)
        return {"summaries": summaries, "total": len(summaries)}

    except HTTPException:
        raise  # a 401/503 from the visibility pass is the answer, not a 500
    except Exception as e:
        logger.error("Summary search failed: %s", e)
        raise HTTPException(status_code=500, detail="Summary search failed")


@router.get("/documents/{document_id}/overview", response_model=KnowledgeGraphDocumentOverviewResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_document_overview",
    error_code_prefix="KNOWLEDGE_GRAPH_ROUTES",
)
async def get_document_overview(
    document_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Get document overview with hierarchical summaries; empty unless the caller may read the document (#16665)."""
    reader = caller_reader(current_user)  # 401 before the try below swallows it
    try:
        from knowledge import get_knowledge_base
        from knowledge.backends import get_async_default_client
        from knowledge.summary_search import SummarySearchService

        if not await document_is_visible(document_id, await get_knowledge_base(), reader):
            return {"document_id": document_id, "document_summary": None, "section_summaries": []}
        summary_svc = SummarySearchService(await get_async_default_client())

        overview = await summary_svc.get_document_overview(UUID(document_id))
        return overview

    except HTTPException:
        raise  # a 401/503 from the visibility pass is the answer, not a 500
    except Exception as e:
        logger.error("Document overview failed for %s: %s", document_id, e)
        raise HTTPException(status_code=500, detail="Document overview failed")


@router.get("/summaries/{summary_id}/drill-down", response_model=KnowledgeGraphDrillDownResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="drill_down_summary",
    error_code_prefix="KNOWLEDGE_GRAPH_ROUTES",
)
async def drill_down_summary(
    summary_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Navigate from summary to children; only summaries of facts the caller may read (#16665)."""
    reader = caller_reader(current_user)  # 401 before the try below swallows it
    try:
        from knowledge import get_knowledge_base
        from knowledge.backends import get_async_default_client
        from knowledge.summary_search import SummarySearchService

        chromadb_client = await get_async_default_client()
        summary_svc = SummarySearchService(chromadb_client)

        result = await summary_svc.drill_down(UUID(summary_id))
        if not result.get("summary"):
            return result
        kb = await get_knowledge_base()
        if not await visible_summaries([result["summary"]], kb, reader):
            return {"summary": None, "children": []}
        return {**result, "children": await visible_summaries(result.get("children") or [], kb, reader)}

    except HTTPException:
        raise  # a 401/503 from the visibility pass is the answer, not a 500
    except Exception as e:
        logger.error("Drill down failed for %s: %s", summary_id, e)
        raise HTTPException(status_code=500, detail="Drill down failed")


# --- Helper functions ---


async def _list_entities_from_redis(redis_client, entity_type, query, limit) -> list:
    """List entities from Redis with optional filtering.

    Helper for list_entities endpoint (#759). Skips index keys
    like entity:<id>:relationships (#1073 SEC-4).
    """
    entities = []
    cursor = 0
    pattern = "entity:*"
    count = 0

    while count < limit:
        cursor, keys = await redis_client.scan(cursor=cursor, match=pattern, count=100)
        for key in keys:
            if count >= limit:
                break
            key_str = decode_redis_value(key)
            if key_str.count(":") > 1:
                continue
            try:
                entity_data = await redis_client.json().get(key)
                if not entity_data:
                    continue
                if entity_type and entity_data.get("entity_type") != entity_type:
                    continue
                if query:
                    name = entity_data.get("name", "").lower()
                    if query.lower() not in name:
                        continue
                entities.append(entity_data)
                count += 1
            except Exception as e:
                logger.debug("Skipping entity key: %s", e)
                continue
        if cursor == 0:
            break

    return entities


async def _get_relationships_from_redis(redis_client, entity_id, relationship_type, limit) -> list:
    """Get relationships for an entity from Redis.

    Helper for get_entity_relationships endpoint (#759). A failed read raises, so the
    route never answers "no relationships" for a store it could not read (#17612).
    """
    relationships = []
    rel_ids = await redis_client.smembers(f"entity:{entity_id}:relationships")
    for rel_id in list(rel_ids)[:limit]:
        rel_data = await redis_client.json().get(f"relationship:{decode_redis_value(rel_id)}")
        if not rel_data:
            continue
        if relationship_type and rel_data.get("relationship_type") != relationship_type:
            continue
        relationships.append(rel_data)

    return relationships
