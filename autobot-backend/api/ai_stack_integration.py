# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AI Stack Integration API - Enhanced AI capabilities for AutoBot.

This module provides comprehensive API endpoints that integrate all AI Stack agents
from the AI Stack role's host (uses NetworkConstants.AI_STACK_VM_IP) with the main AutoBot backend.
"""

from typing import List

from fastapi import APIRouter, Depends, HTTPException

from api.ai_stack_multi_agent import multi_agent_query  # noqa: F401 - re-exported for existing importers
from api.ai_stack_multi_agent import router as _multi_agent_router
from api.embedding_refusal import reraise_http_or_refusal
from api.schemas_agent import (
    ComprehensiveResearchData,
    KnowledgeSearchData,
)
from api.schemas_ai_stack import (
    AIStackAgentsData,
    ChatResult,
    ClassificationResult,
    CodeSearchResult,
    DevelopmentSpeedupResult,
    DocumentAnalysisResult,
    KnowledgeExtractionResult,
    QueryReformulationResult,
    RAGQueryResult,
    SystemKnowledgeResult,
    WebResearchResult,
)
from api.schemas_common import DataResponse
from api.schemas_knowledge import (
    ChatRequest,
    ComprehensiveResearchRequest,
    ContentClassificationRequest,
    DevelopmentAnalysisRequest,
    KbCodeSearchRequest,
    KnowledgeExtractionRequest,
    RAGQueryRequest,
)
from api.system_health import register_singleton_probe
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.embedding_model import failed_search_note
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import peek_module_slot
from chat_command_gate import guard_client_chat
from dependencies import provide_knowledge_base
from knowledge.quarantine import RESEARCH_QUARANTINE_FILTER
from knowledge.remote_read import admit_remote_read, remote_read_is_admin
from knowledge.search_filters import (
    filter_for_caller,
    filter_for_user_id,
    scoped_reader,
)
from services.ai_stack_client import AIStackError, get_ai_stack_client
from type_defs.common import Metadata

# Import shared response utilities (Issue #292 - Eliminate duplicate code)
from utils.response_helpers import create_success_response

logger = get_logger(__name__)

# ====================================================================
# Router Configuration
# ====================================================================

router = APIRouter(tags=["ai-stack"])

# Multi-agent orchestration (dispatch helpers + `/orchestrate/multi-agent-query`)
# lives in api/ai_stack_multi_agent.py (#16716 -- keeps this file under
# scripts/check_python_file_size.py's ceiling; see that module's docstring).
# Mounted the same way api/analytics.py composes its own split sub-routers.
router.include_router(_multi_agent_router)

# ====================================================================
# Utility Functions (imported from backend.utils.response_helpers)
# ====================================================================
# handle_ai_stack_error and create_success_response are imported from
# backend.utils.response_helpers (Issue #292 - Eliminate duplicate code)


# ====================================================================
# Health and Status Endpoints
# ====================================================================


register_singleton_probe("ai_stack", peek_module_slot("services.ai_stack_client", "_ai_stack_client"))


@router.get("/agents", response_model=DataResponse[AIStackAgentsData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_ai_agents",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def list_ai_agents(admin_check: bool = Depends(check_admin_permission)):
    """
    List all available AI agents.

    Issue #744: Requires admin authentication.
    """
    ai_client = await get_ai_stack_client()
    agents = await ai_client.list_available_agents()

    return create_success_response(agents, "AI agents retrieved successfully")


# ====================================================================
# RAG (Retrieval-Augmented Generation) Endpoints
# ====================================================================


@router.post("/rag/query", response_model=DataResponse[RAGQueryResult])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="rag_query",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def rag_query(
    request: RAGQueryRequest,
    admin_check: bool = Depends(check_admin_permission),
    knowledge_base=Depends(provide_knowledge_base),
    current_user: dict = Depends(get_current_user),
):
    """
    Perform advanced RAG query with document synthesis.

    This endpoint combines the AutoBot knowledge base with AI Stack's
    RAG agent for enhanced retrieval and generation capabilities.

    Issue #744: Requires admin authentication.
    Issue #16654/#16745: the admin gate does not bypass fact visibility -- KB
    documents feeding RAG synthesis are scoped to the caller, same as any other
    RAG-bound read, since an admin's RAG synthesis gets no special bypass.
    """
    ai_client = await get_ai_stack_client()

    # First, search local knowledge base if no documents provided
    documents = request.documents
    if not documents and knowledge_base:
        try:
            # Issue #13009: exclude quarantined research facts (#12622).
            kb_results = await knowledge_base.search(
                query=request.query, top_k=request.max_results, filters=RESEARCH_QUARANTINE_FILTER
            )
            kb_results = kb_results if isinstance(kb_results, list) else []
            documents = await filter_for_user_id(kb_results, knowledge_base, scoped_reader(current_user))  # #19860
        except Exception as e:
            reraise_http_or_refusal(e)  # 401, audit 503 (#19860) and a failed search (#22373) are answers
            logger.warning("Knowledge base search failed: %s", e)
            documents = []

    # Perform RAG query with AI Stack
    rag_result = await ai_client.rag_query(
        query=request.query,
        documents=documents,
        context=request.context,
        max_results=request.max_results,
    )

    return create_success_response(rag_result, "RAG query completed successfully")


@router.post("/rag/reformulate", response_model=DataResponse[QueryReformulationResult])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="reformulate_query",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def reformulate_query(
    query: str,
    context: str | None = None,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Reformulate query for better retrieval results.

    Issue #744: Requires admin authentication.
    """
    ai_client = await get_ai_stack_client()
    result = await ai_client.reformulate_query(query, context)

    return create_success_response(result, "Query reformulated successfully")


@router.post("/rag/analyze-documents", response_model=DataResponse[DocumentAnalysisResult])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="analyze_documents",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def analyze_documents(documents: List[Metadata], admin_check: bool = Depends(check_admin_permission)):
    """
    Analyze and synthesize multiple documents.

    Issue #744: Requires admin authentication.
    """
    ai_client = await get_ai_stack_client()
    result = await ai_client.analyze_documents(documents)

    return create_success_response(result, "Document analysis completed successfully")


# ====================================================================
# Chat Endpoints
# ====================================================================


@router.post("/chat", response_model=DataResponse[ChatResult])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="chat",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def chat(
    request: ChatRequest,
    admin_check: bool = Depends(check_admin_permission),
    knowledge_base=Depends(provide_knowledge_base),
    current_user: dict = Depends(get_current_user),
):
    """
    Chat with AI Stack integration and knowledge base support.

    This endpoint provides intelligent conversation with access to
    knowledge base and advanced AI reasoning capabilities.

    Issue #744: Requires admin authentication.
    Issue #16654/#16745: the admin gate does not bypass fact visibility -- an
    admin's chat gets no read bypass, so KB context is scoped to the caller
    before it reaches the chat prompt.
    """
    guard_client_chat(request)  # #24482
    ai_client = await get_ai_stack_client()

    # Enhance context with knowledge base if requested
    enhanced_context = request.context
    if request.use_knowledge_base and knowledge_base:
        try:
            # Search knowledge base for relevant context
            # Issue #13009: exclude quarantined research facts (#12622).
            kb_context = await knowledge_base.search(query=request.message, top_k=5, filters=RESEARCH_QUARANTINE_FILTER)
            kb_context = kb_context if isinstance(kb_context, list) else []
            kb_context = await filter_for_user_id(kb_context, knowledge_base, scoped_reader(current_user))  # #19860
            if kb_context:
                kb_summary = "\n".join([f"- {item.get('content', '')[:200]}..." for item in kb_context[:3]])
                enhanced_context = f"{request.context or ''}\n\nRelevant knowledge:\n{kb_summary}"
        except HTTPException:  # 401 / 503 (audit unavailable) are answers, not a failed search (#19860)
            raise
        except Exception as e:
            logger.warning("Knowledge base context enhancement failed: %s", e)
            enhanced_context = f"{request.context or ''}\n\n{failed_search_note(e)}".strip() or None

    # Get response from AI Stack chat agent
    chat_result = await ai_client.chat_message(
        message=request.message,
        context=enhanced_context,
        chat_history=request.chat_history,
    )

    return create_success_response(chat_result, "AI Stack chat completed successfully")


# ====================================================================
# Knowledge Enhancement Endpoints
# ====================================================================


@router.post("/knowledge/extract", response_model=DataResponse[KnowledgeExtractionResult])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="extract_knowledge",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def extract_knowledge(
    request: KnowledgeExtractionRequest,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Extract structured knowledge from content.

    Issue #744: Requires admin authentication.
    """
    ai_client = await get_ai_stack_client()
    result = await ai_client.extract_knowledge(
        content=request.content,
        content_type=request.content_type,
        extraction_mode=request.extraction_mode,
    )

    return create_success_response(result, "Knowledge extraction completed successfully")


def _as_hit_list(raw) -> list:
    """The hits of a ``KB.search`` answer: a basic-mode list, or the ``results`` of an enhanced-mode dict."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get("results"), list):
        return raw["results"]
    logger.warning("Local KB search returned an unrecognised shape (%s); no hits used", type(raw).__name__)
    return []


async def _local_kb_hits(knowledge_base, query: str, max_results: int, current_user: dict) -> list:
    """Local KB hits the caller may read (#16665); quarantined research facts are excluded (#13009, #12622)."""
    try:
        raw = await knowledge_base.search(query=query, top_k=max_results, filters=RESEARCH_QUARANTINE_FILTER)
        return await filter_for_caller(_as_hit_list(raw), knowledge_base, current_user)
    except Exception as e:
        reraise_http_or_refusal(e)  # 401, audit 503 and a failed search (#22373) are answers, not an empty list
        logger.warning("Local KB search failed: %s", e)
        return []


async def _remote_kb_search(ai_client, query: str, search_type: str, max_results: int) -> dict:
    """The AI Stack's own search. The route is admin-only; the call carries no caller identity.

    Its backing store is not in this repo (``autobot-ai-stack`` holds only a README; the agent is reached
    through ``services/ai_stack_client.py`` ``search_knowledge``), so it is not caller-scoped here: an admin
    reads any fact on this explicit read API (#16665), and the caller admits it first, audited (#19646).
    """
    try:
        return await ai_client.search_knowledge(query=query, search_type=search_type, max_results=max_results)
    except AIStackError as e:
        logger.warning("AI Stack search failed: %s", e)
        return {}


async def _remote_half(ai_client, query: str, search_type: str, max_results: int, current_user: dict) -> dict:
    """The remote half: an admin's read, audited first (503 if it cannot be); empty for anyone else (#19646)."""
    if not remote_read_is_admin(current_user):
        return {}
    await admit_remote_read(current_user, "knowledge_search")
    return await _remote_kb_search(ai_client, query, search_type, max_results)


@router.post("/knowledge/search", response_model=DataResponse[KnowledgeSearchData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="knowledge_search",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def knowledge_search(
    query: str,
    search_type: str = "comprehensive",
    max_results: int = 10,
    admin_check: bool = Depends(check_admin_permission),
    knowledge_base=Depends(provide_knowledge_base),
    current_user: dict = Depends(get_current_user),
):
    """
    Knowledge search combining local KB and AI Stack capabilities.

    Issue #744: Requires admin authentication.
    Issue #16665: an explicit read API, not prompt grounding -- local KB hits are
    scoped to the caller (an admin reads any fact, audited).
    """
    ai_client = await get_ai_stack_client()
    results = {}
    if knowledge_base:
        results["local_kb"] = await _local_kb_hits(knowledge_base, query, max_results, current_user)
    results["rag_augmented"] = await _remote_half(ai_client, query, search_type, max_results, current_user)

    return create_success_response(results, "AI Stack knowledge search completed")


@router.get("/knowledge/system", response_model=DataResponse[SystemKnowledgeResult])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_system_knowledge",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def get_system_knowledge(
    knowledge_category: str | None = None,
    admin_check: bool = Depends(check_admin_permission),
    current_user: dict = Depends(get_current_user),
):
    """
    Get system-wide knowledge insights.

    Issue #744: Requires admin authentication.
    #16665: the remote read is audited before the call (``knowledge.remote_read``).
    """
    await admit_remote_read(current_user, "knowledge_system")
    ai_client = await get_ai_stack_client()
    result = await ai_client.get_system_knowledge(knowledge_category)

    return create_success_response(result, "System knowledge retrieved successfully")


# ====================================================================
# Research Endpoints
# ====================================================================


@router.post("/research/comprehensive", response_model=DataResponse[ComprehensiveResearchData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="comprehensive_research",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def comprehensive_research(
    request: ComprehensiveResearchRequest, admin_check: bool = Depends(check_admin_permission)
):
    """
    Perform comprehensive research with multiple AI agents.

    Issue #744: Requires admin authentication.
    """
    ai_client = await get_ai_stack_client()
    results = {}

    # Core research
    research_result = await ai_client.research_query(
        query=request.query,
        research_depth=request.research_depth,
        sources=request.sources,
    )
    results["research"] = research_result

    # Web research if requested
    if request.include_web:
        try:
            web_result = await ai_client.web_research(query=request.query, max_pages=10, include_analysis=True)
            results["web_research"] = web_result
        except AIStackError as e:
            logger.warning("Web research failed: %s", e)
            results["web_research"] = {"error": "Internal server error"}

    return create_success_response(results, "Comprehensive research completed successfully")


@router.post("/research/web", response_model=DataResponse[WebResearchResult])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="web_research",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def web_research(
    query: str,
    max_pages: int = 10,
    include_analysis: bool = True,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Perform web research with analysis.

    Issue #744: Requires admin authentication.
    """
    ai_client = await get_ai_stack_client()
    result = await ai_client.web_research(query=query, max_pages=max_pages, include_analysis=include_analysis)

    return create_success_response(result, "Web research completed successfully")


# ====================================================================
# Development & Code Analysis Endpoints
# ====================================================================


@router.post("/development/search-code", response_model=DataResponse[CodeSearchResult])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="search_code",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def search_code(request: KbCodeSearchRequest, admin_check: bool = Depends(check_admin_permission)):
    """
    Search codebase using NPU-accelerated AI.

    Issue #744: Requires admin authentication.
    """
    ai_client = await get_ai_stack_client()
    result = await ai_client.search_code(
        query=request.query,
        search_scope=request.search_scope,
        include_npu=request.include_npu,
    )

    return create_success_response(result, "Code search completed successfully")


@router.post("/development/analyze-speedup", response_model=DataResponse[DevelopmentSpeedupResult])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="analyze_development_speedup",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def analyze_development_speedup(
    request: DevelopmentAnalysisRequest,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Analyze codebase for development speedup opportunities.

    Issue #744: Requires admin authentication.
    """
    ai_client = await get_ai_stack_client()
    result = await ai_client.analyze_development_speedup(
        code_path=request.code_path, analysis_type=request.analysis_type
    )

    return create_success_response(result, "Development speedup analysis completed successfully")


# ====================================================================
# Content Classification Endpoints
# ====================================================================


@router.post("/classification/classify", response_model=DataResponse[ClassificationResult])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="classify_content",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def classify_content(
    request: ContentClassificationRequest,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Classify content using AI classification agents.

    Issue #744: Requires admin authentication.
    """
    ai_client = await get_ai_stack_client()
    result = await ai_client.classify_content(
        content=request.content, classification_types=request.classification_types
    )

    return create_success_response(result, "Content classification completed successfully")


# ====================================================================
# Multi-Agent Orchestration Endpoints
# ====================================================================
# `_query_*_agent`, `_execute_agent_query`, `_execute_parallel_agents`,
# `_execute_sequential_agents` and the `/orchestrate/multi-agent-query`
# route (`multi_agent_query`) live in api/ai_stack_multi_agent.py -- see the
# `router.include_router(...)` call and that module's docstring above.


# ====================================================================
# Legacy Compatibility Endpoints
# ====================================================================


@router.post("/legacy/rag-search", response_model=DataResponse[RAGQueryResult])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="legacy_rag_search",
    error_code_prefix="AI_STACK_INTEGRATION",
)
async def legacy_rag_search(
    query: str,
    max_results: int = 10,
    admin_check: bool = Depends(check_admin_permission),
):
    """
    Legacy RAG search endpoint for backward compatibility.

    Issue #744: Requires admin authentication.
    """
    request = RAGQueryRequest(query=query, max_results=max_results)
    return await rag_query(request)
