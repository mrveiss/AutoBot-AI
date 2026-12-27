#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Chat Knowledge API — session-scoped knowledge lifecycle management.

Authentication and authorization (#16375, #17722):
    Gated with ``get_current_user``; every chat id a request names is checked
    for ownership by ``api/chat_knowledge_access.py``.

Responsibility (issue #3336):
    This module owns all knowledge operations that are **scoped to a chat
    session**.  It is mounted at ``/api/chat-knowledge/*``.

Scope:
    - Creating and updating per-session knowledge contexts (topic, keywords,
      user ownership).
    - Associating or uploading files to a specific chat session.
    - Adding *temporary* knowledge facts that live only for the duration of
      a session.
    - Presenting pending-decision facts to the user and applying
      add-to-KB / keep-temporary / delete decisions.
    - Compiling an entire chat conversation into a permanent KB entry.
    - Session-fact preservation before conversation deletion (issue #547).

What does NOT belong here:
    - General KB document management (ingestion, tagging, categories) →
      api/knowledge.py  (mounted at ``/api/knowledge_base/*``)
    - LLM-mediated librarian queries → api/kb_librarian.py

Overlap note (issue #3336):
    The ``POST /search`` endpoint in this module delegates to
    ``KnowledgeBase.search()`` *and* additionally searches in-memory
    temporary facts for the requesting session.  It is NOT a duplicate of
    ``POST /api/knowledge_base/search``: it adds session-scoped temporary
    results that the global endpoint cannot see.  Keep both; they serve
    different consumers.
"""

import os

import aiofiles
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from api.chat_knowledge_access import (
    chats_of_caller,
    context_owner_id,
    own_chat_file,
    require_chat_ids_access,
)
from api.chat_knowledge_manager import get_chat_knowledge_manager_instance
from api.chat_knowledge_prompt import TranscriptRefused
from api.schemas_common import DataResponse
from api.schemas_knowledge import (
    AddKnowledgeRequest,
    AssociateFileRequest,
    ChatKnowledgeCompileData,
    ChatKnowledgeContextData,
    ChatKnowledgeDecisionData,
    ChatKnowledgeFileAssocData,
    ChatKnowledgePendingData,
    ChatKnowledgeSearchRequest,
    ChatKnowledgeSearchResultData,
    ChatKnowledgeTempData,
    ChatKnowledgeUploadData,
    CompileChatRequest,
    CreateContextRequest,
    FileAssociationType,
    KnowledgeDecision,
    KnowledgeDecisionRequest,
)
from api.user_management.dependencies import get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from chat_history.summarization_prompt import SummarizationFailed
from knowledge.search_filters import scoped_reader
from security.session_company import require_session_company
from security.upload_filename_policy import require_safe_upload

logger = get_logger(__name__)

# #16375, #17722: gated at the ROUTER so a route added later inherits it. `get_current_user`, not an admin gate:
# these are users operating on their own conversations.
router = APIRouter(
    tags=["chat_knowledge"],
    dependencies=[Depends(get_current_user), Depends(require_session_company), Depends(require_chat_ids_access)],
)

# #16490: DELETE /context/{chat_id} and the /context-orphans cleanup routes live in a sibling module (this file is
# at scripts/check_python_file_size.py's MAX_LINES, like chat_knowledge_manager.py/chat_knowledge_prompt.py, #15160).
from api.chat_knowledge_delete import router as _delete_router

router.include_router(_delete_router)


async def _file_context_for_owner(manager, chat_id: str, current_user, request: Request) -> None:
    """Give the chat's context its owner before something is added to it or filed from it (#17722)."""
    await manager.create_or_update_context(chat_id, user_id=await context_owner_id(chat_id, current_user, request))


@router.post("/context/create", response_model=DataResponse[ChatKnowledgeContextData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="create_chat_context",
    error_code_prefix="CHAT_KNOWLEDGE",
)
async def create_chat_context(request_data: CreateContextRequest, request: Request, user=Depends(get_current_user)):
    """Create or update knowledge context for a chat (Issue #688: added user_id)."""
    try:
        manager = await get_chat_knowledge_manager_instance(request)
        context = await manager.create_or_update_context(
            chat_id=request_data.chat_id,
            topic=request_data.topic,
            keywords=request_data.keywords,
            user_id=await context_owner_id(request_data.chat_id, user, request),  # #17722: never the body
        )

        return {
            "success": True,
            "data": {
                "success": True,
                "chat_id": context.chat_id,
                "topic": context.topic,
                "keywords": context.keywords,
                "user_id": context.user_id,
                "created_at": context.created_at.isoformat(),
                "updated_at": context.updated_at.isoformat(),
            },
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to create context: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/files/associate", response_model=DataResponse[ChatKnowledgeFileAssocData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="associate_file_with_chat",
    error_code_prefix="CHAT_KNOWLEDGE",
)
async def associate_file_with_chat(request_data: AssociateFileRequest, request: Request):
    """Associate a file with a chat session"""
    try:
        manager = await get_chat_knowledge_manager_instance(request)
        files = manager.file_associations
        association = await manager.associate_file(
            chat_id=request_data.chat_id,
            file_path=await own_chat_file(
                manager.storage_dir, files, request_data.chat_id, request_data.file_path, request
            ),
            association_type=request_data.association_type,
            metadata=request_data.metadata,
        )

        return {
            "success": True,
            "data": {
                "success": True,
                "file_id": association.file_id,
                "file_name": association.file_name,
                "association_type": association.association_type.value,
                "created_at": association.created_at.isoformat(),
            },
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to associate file: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/files/upload/{chat_id}", response_model=DataResponse[ChatKnowledgeUploadData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="upload_file_to_chat",
    error_code_prefix="CHAT_KNOWLEDGE",
)
async def upload_file_to_chat(
    chat_id: str,
    request: Request,
    file: UploadFile = File(...),
    association_type: str = Form(default="upload"),
):
    """Upload a file and associate it with a chat"""
    try:
        require_safe_upload(file.filename)  # #19088: type gate before anything is stored
        manager = await get_chat_knowledge_manager_instance(request)

        # Save uploaded file (#1721)
        from autobot_shared.security.path_validator import validate_relative_path

        safe_name = f"{chat_id}_{os.path.basename(file.filename)}"
        file_path = str(
            validate_relative_path(
                safe_name,
                manager.storage_dir,
            )
        )

        content = await file.read()
        try:
            async with aiofiles.open(file_path, "wb") as f:
                await f.write(content)
        except OSError as e:
            logger.error("Failed to write uploaded file %s: %s", file_path, e)
            raise HTTPException(status_code=500, detail="Failed to save file")

        # Associate with chat
        association = await manager.associate_file(
            chat_id=chat_id,
            file_path=file_path,
            association_type=FileAssociationType(association_type),
            metadata={"original_filename": file.filename},
        )

        return {"success": True, "data": {"success": True, "file_id": association.file_id, "file_path": file_path}}

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to upload file: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/knowledge/add_temporary", response_model=DataResponse[ChatKnowledgeTempData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="add_temporary_knowledge",
    error_code_prefix="CHAT_KNOWLEDGE",
)
async def add_temporary_knowledge(
    request_data: AddKnowledgeRequest, request: Request, current_user=Depends(get_current_user)
):
    """Add temporary knowledge to chat context"""
    try:
        manager = await get_chat_knowledge_manager_instance(request)
        await _file_context_for_owner(manager, request_data.chat_id, current_user, request)
        knowledge_id = await manager.add_temporary_knowledge(
            chat_id=request_data.chat_id, content=request_data.content, metadata=request_data.metadata
        )

        return {"success": True, "data": {"success": True, "knowledge_id": knowledge_id}}

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to add temporary knowledge: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/knowledge/pending/{chat_id}", response_model=DataResponse[ChatKnowledgePendingData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_pending_knowledge_decisions",
    error_code_prefix="CHAT_KNOWLEDGE",
)
async def get_pending_knowledge_decisions(chat_id: str, request: Request):
    """Get knowledge items pending user decision"""
    try:
        manager = await get_chat_knowledge_manager_instance(request)
        pending_items = await manager.get_knowledge_for_decision(chat_id)

        return {
            "success": True,
            "data": {
                "success": True,
                "pending_items": pending_items,
                "count": len(pending_items),
            },
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get pending knowledge: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/knowledge/decide", response_model=DataResponse[ChatKnowledgeDecisionData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="apply_knowledge_decision",
    error_code_prefix="CHAT_KNOWLEDGE",
)
async def apply_knowledge_decision(request_data: KnowledgeDecisionRequest, request: Request):
    """Apply user decision for temporary knowledge"""
    try:
        manager = await get_chat_knowledge_manager_instance(request)
        success = await manager.apply_knowledge_decision(
            chat_id=request_data.chat_id,
            knowledge_id=request_data.knowledge_id,
            decision=request_data.decision,
        )

        if not success and request_data.decision == KnowledgeDecision.ADD_TO_KB:
            # The page reads the status only: a note that was not stored must not look stored (#19160).
            raise HTTPException(status_code=500, detail="The knowledge could not be added to the knowledge base")
        outcome = "applied" if success else "could not be applied"
        return {
            "success": success,
            "data": {"success": success, "message": f"Knowledge {request_data.decision.value} {outcome}"},
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to apply knowledge decision: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/compile", response_model=DataResponse[ChatKnowledgeCompileData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="compile_chat_to_knowledge",
    error_code_prefix="CHAT_KNOWLEDGE",
)
async def compile_chat_to_knowledge(
    request_data: CompileChatRequest, request: Request, current_user=Depends(get_current_user)
):
    """Compile entire chat conversation to knowledge base"""
    try:
        manager = await get_chat_knowledge_manager_instance(request)
        await _file_context_for_owner(manager, request_data.chat_id, current_user, request)
        compiled = await manager.compile_chat_to_knowledge(
            chat_id=request_data.chat_id,
            title=request_data.title,
            include_system_messages=request_data.include_system_messages,
        )

        return {"success": True, "data": {"success": True, "compiled": compiled}}

    except HTTPException:
        raise
    except TranscriptRefused as e:
        # #15700: a refused transcript is the user's to fix, not a server fault.
        raise HTTPException(status_code=422, detail=str(e))
    except SummarizationFailed as e:
        logger.error("Chat summarisation failed (#20852): %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")
    except Exception as e:
        logger.error("Failed to compile chat: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.post("/search", response_model=DataResponse[ChatKnowledgeSearchResultData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="search_chat_knowledge",
    error_code_prefix="CHAT_KNOWLEDGE",
)
async def search_chat_knowledge(
    request_data: ChatKnowledgeSearchRequest, request: Request, current_user=Depends(get_current_user)
):
    """Search knowledge across chats or within specific chat"""
    try:
        manager = await get_chat_knowledge_manager_instance(request)
        readable = [] if request_data.chat_id else await chats_of_caller(current_user, manager.chat_contexts, request)
        results = await manager.search_chat_knowledge(
            query=request_data.query,
            chat_id=request_data.chat_id,
            include_temporary=request_data.include_temporary,
            readable_chat_ids=readable,  # #19581
            user_id=scoped_reader(current_user),  # #16665
        )

        return {"success": True, "data": {"success": True, "results": results, "count": len(results)}}

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to search knowledge: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


@router.get("/context/{chat_id}", response_model=DataResponse[ChatKnowledgeContextData])
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_chat_context",
    error_code_prefix="CHAT_KNOWLEDGE",
)
async def get_chat_context(chat_id: str, request: Request):
    """Get complete knowledge context for a chat"""
    try:
        manager = await get_chat_knowledge_manager_instance(request)
        context = manager.chat_contexts.get(chat_id)

        if not context:
            return {"success": False, "message": "No context found for chat", "data": None}

        file_associations = manager.file_associations.get(chat_id, [])

        return {
            "success": True,
            "data": {
                "success": True,
                "chat_id": context.chat_id,
                "topic": context.topic,
                "keywords": context.keywords,
                "created_at": context.created_at.isoformat(),
                "updated_at": context.updated_at.isoformat(),
                "temporary_knowledge_count": len(context.temporary_knowledge),
                "persistent_knowledge_count": len(context.persistent_knowledge_ids),
                "file_count": len(file_associations),
                "files": [
                    {
                        "file_id": f.file_id,
                        "file_name": f.file_name,
                        "type": f.association_type.value,
                        "size": f.size_bytes,
                    }
                    for f in file_associations
                ],
            },
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get chat context: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error")


# ============================================================================
# Session Facts Endpoints (Issue #547)
# ============================================================================

# Registered last, where these routes were defined, so the published route order stays the same.
from api.chat_knowledge_session_facts import router as _session_facts_router

router.include_router(_session_facts_router)
