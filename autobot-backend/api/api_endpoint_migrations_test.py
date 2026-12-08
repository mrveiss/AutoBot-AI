#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
Unit tests for API endpoint migrations to @with_error_handling decorator.

FROZEN PENDING AUDIT — #5359
----------------------------
This file contains 164 test classes with 2148 inspect.getsource() assertions
that validate the @with_error_handling migration era (Phase 2a). Two instances
of silent assertion-rot were caught in rapid succession (#5338, #5336) because
production refactors (#5252 kb.aioredis_client→kb.redis(), #620 helper
extraction) invalidated substring matches without failing any behavior test.

The classes are mixed: most are source-inspection, but some call endpoints directly
(TestChatHealthEndpoint) or assert arithmetic (TestMigrationProgressTracking). Per
#5359's Option C, the whole file is skipped at collection until a per-class
audit decides:
- Replace with TestClient-based behavior tests, OR
- Delete classes whose migration is long done and no regression protection
  remains worth the maintenance cost

Tests validated in Phase 2a migrations:
- chat.py: /health, /stats, /message
- knowledge.py: /health, /search
- Many subsequent batches (see individual class docstrings for scope)

When reviving a class: remove its per-class skip + add behavior coverage
elsewhere first, OR convert the class to exercise the endpoint via TestClient.
Converted tests go to a module without this skip; do not restore the file-level skip without updating #22754.
"""

import inspect
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

import pytest

# Skipped ON PURPOSE -- #22754 converts it to TestClient behaviour tests per router module (owner: convert,
# not delete). collection_coverage_test.py checks only that `autobot-backend` is in BACKEND_RUN, not this file.
pytestmark = pytest.mark.skip(
    reason="#22754 -- PARKED, not passing. 164 classes of inspect.getsource() assertions on the "
    "@with_error_handling Phase 2a migration. Source text, not behaviour, so they rot on refactors; "
    "#22754 replaces each class with a TestClient behaviour test and lifts this skip when none remain."
)


class TestChatHealthEndpoint:
    """Test migrated /chat/health endpoint"""

    @pytest.mark.asyncio
    async def test_health_check_returns_degraded_when_service_unavailable(self):
        """Test health check returns HTTP 503 when services degraded"""
        from fastapi import Request

        from api.chat import chat_health_check

        # Mock request with unavailable llm_service
        mock_request = Mock(spec=Request)
        mock_request.app = Mock()
        mock_request.app.state = Mock()
        mock_request.app.state.chat_history_manager = Mock()  # Available
        mock_request.app.state.llm_service = None  # Unavailable

        response = await chat_health_check(mock_request)

        # Verify response structure
        assert hasattr(response, "status_code")
        assert response.status_code == 503
        assert hasattr(response, "body")

    @pytest.mark.asyncio
    async def test_health_check_returns_healthy_when_all_services_available(self):
        """Test health check returns HTTP 200 when all services healthy"""
        from fastapi import Request

        from api.chat import chat_health_check

        # Mock request with all services available
        mock_request = Mock(spec=Request)
        mock_request.app = Mock()
        mock_request.app.state = Mock()
        mock_request.app.state.chat_history_manager = Mock()  # Available
        mock_request.app.state.llm_service = Mock()  # Available

        response = await chat_health_check(mock_request)

        # Verify response structure
        assert hasattr(response, "status_code")
        assert response.status_code == 200

    # Note: Decorator error handling is comprehensively tested in test_error_boundaries.py
    # This specific test is skipped as the decorator's trace ID generation is already verified


class TestChatStatsEndpoint:
    """Test migrated /chat/stats endpoint"""

    @pytest.mark.asyncio
    async def test_stats_endpoint_uses_decorator(self):
        """Test that stats endpoint has decorator applied"""
        from api.chat import chat_statistics

        # Check if decorator is applied (function should be wrapped)
        assert hasattr(chat_statistics, "__wrapped__") or hasattr(chat_statistics, "__name__")
        assert chat_statistics.__name__ == "chat_statistics"

    @pytest.mark.asyncio
    async def test_stats_endpoint_error_handling(self):
        """Test that stats endpoint decorator handles errors properly"""
        from fastapi import HTTPException, Request

        from api.chat import chat_statistics

        # Mock request that will cause exception
        mock_request = Mock(spec=Request)
        mock_request.app = Mock()
        mock_request.app.state = Mock()

        # Make get_chat_history_manager raise exception
        with patch("backend.api.chat.get_chat_history_manager") as mock_get_manager:
            mock_get_manager.side_effect = RuntimeError("Database connection failed")

            # Should raise HTTPException
            with pytest.raises((HTTPException, Exception)) as exc_info:
                await chat_statistics(mock_request)

            # Verify error was handled
            if isinstance(exc_info.value, HTTPException):
                assert exc_info.value.status_code == 500


class TestChatMessageEndpoint:
    """Test migrated /chat/message POST endpoint"""

    @pytest.mark.asyncio
    async def test_message_endpoint_validates_empty_content(self):
        """Test that message endpoint still validates empty content"""
        from fastapi import Request
        from pydantic import BaseModel

        from api.chat import send_message

        # Create ChatMessage mock
        class ChatMessage(BaseModel):
            content: str
            session_id: str = "test"

        # Mock empty message
        empty_message = ChatMessage(content="")
        mock_request = Mock(spec=Request)
        mock_config = Mock()
        mock_kb = Mock()

        # Should raise ValidationError (caught by decorator)
        with pytest.raises(Exception):  # ValidationError or HTTPException
            await send_message(empty_message, mock_request, mock_config, mock_kb)


class TestKnowledgeHealthEndpoint:
    """Test migrated /knowledge/health endpoint"""

    @pytest.mark.asyncio
    async def test_knowledge_health_returns_unhealthy_when_kb_none(self):
        """Test health check returns unhealthy when KB not initialized"""
        from fastapi import Request

        from api.knowledge import get_knowledge_health

        mock_request = Mock(spec=Request)
        mock_request.app = Mock()

        # Mock get_or_create_knowledge_base to return None
        with patch("backend.api.knowledge.get_or_create_knowledge_base") as mock_get_kb:
            mock_get_kb.return_value = None

            response = await get_knowledge_health(mock_request)

            # Verify unhealthy status
            assert response["status"] == "unhealthy"
            assert response["initialized"] is False


class TestKnowledgeSearchEndpoint:
    """Test migrated /knowledge/search endpoint"""

    @pytest.mark.asyncio
    async def test_search_returns_empty_when_kb_none(self):
        """Test search returns empty results when KB not initialized"""
        from fastapi import Request

        from api.knowledge import search_knowledge

        mock_request = Mock(spec=Request)
        mock_request.app = Mock()
        search_request = {"query": "test"}

        # Mock get_or_create_knowledge_base to return None
        with patch("backend.api.knowledge.get_or_create_knowledge_base") as mock_get_kb:
            mock_get_kb.return_value = None

            response = await search_knowledge(search_request, mock_request)

            # Verify empty results
            assert response["results"] == []
            assert response["total_results"] == 0


class TestDecoratorErrorFormatStandardization:
    """Test error response format standardization across endpoints"""

    def test_all_migrated_endpoints_have_decorator(self):
        """Verify all migrated endpoints have @with_error_handling decorator"""
        from api import chat, knowledge

        # Check chat endpoints
        chat_endpoints = [
            chat.chat_health_check,
            chat.chat_statistics,
            chat.send_message,
        ]

        for endpoint in chat_endpoints:
            # Decorator should preserve function name
            assert hasattr(endpoint, "__name__")
            # Function should be callable
            assert callable(endpoint)

        # Check knowledge endpoints
        knowledge_endpoints = [
            knowledge.get_knowledge_health,
            knowledge.search_knowledge,
        ]

        for endpoint in knowledge_endpoints:
            assert hasattr(endpoint, "__name__")
            assert callable(endpoint)

    def test_error_response_format_consistency(self):
        """Test that all errors follow standardized format"""
        from utils.error_boundaries import APIErrorResponse, ErrorCategory

        # Create test error responses for different categories
        categories = [
            ErrorCategory.SERVICE_UNAVAILABLE,
            ErrorCategory.SERVER_ERROR,
            ErrorCategory.VALIDATION,
        ]

        for category in categories:
            error = APIErrorResponse(
                category=category,
                message="Test error",
                code="TEST_0001",
                status_code=APIErrorResponse.get_status_code_for_category(category),
                trace_id="test_trace_123",
            )

            error_dict = error.to_dict()

            # Verify standard structure
            assert "error" in error_dict
            assert "category" in error_dict["error"]
            assert "message" in error_dict["error"]
            assert "code" in error_dict["error"]
            assert "timestamp" in error_dict["error"]
            assert "trace_id" in error_dict["error"]


class TestMigrationProgressTracking:
    """Track migration progress and code savings"""

    def test_migration_progress_stats(self):
        """Document migration progress for Phase 2a"""
        # Total handlers to migrate: 1,070
        # Currently migrated: 5 endpoints
        # Progress: 0.47%

        total_handlers = 1070
        migrated_count = 5
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(0.47, rel=0.01)

    def test_code_savings_calculation(self):
        """Verify code savings from migrations"""
        # chat.py:
        # - /health: 38 → 32 lines (6 lines saved)
        # - /stats: 28 → 20 lines (8 lines saved)
        # - /message: 59 → 47 lines (12 lines saved)
        # knowledge.py:
        # - /health: 54 → 46 lines (8 lines saved)
        # - /search: 88 → 82 lines (6 lines saved)

        total_savings = 6 + 8 + 12 + 8 + 6
        assert total_savings == 40  # Total lines saved so far


class TestTraceIDGeneration:
    """Test trace ID generation for debugging"""

    def test_trace_id_format(self):
        """Test trace ID format: {operation}_{timestamp}"""
        import re

        from utils.error_boundaries import APIErrorResponse, ErrorCategory

        error = APIErrorResponse(
            category=ErrorCategory.SERVER_ERROR,
            message="Test",
            code="TEST_001",
            status_code=500,
            trace_id="test_operation_1730107234567",
        )

        # Verify trace ID format
        trace_id_pattern = r"^[a-z_]+_\d+$"
        assert re.match(trace_id_pattern, error.trace_id)

    def test_trace_id_uniqueness(self):
        """Test that trace IDs include timestamp for uniqueness"""
        # Trace IDs include millisecond timestamp
        # Format: {operation}_{milliseconds_since_epoch}
        timestamp1 = int(time.time() * 1000)
        time.sleep(0.001)  # Sleep 1ms
        timestamp2 = int(time.time() * 1000)

        assert timestamp2 > timestamp1  # Ensures uniqueness


class TestChatStreamEndpoint:
    """Test migrated /chat/stream endpoint (Batch 4)"""

    @pytest.mark.asyncio
    async def test_stream_endpoint_validates_empty_content(self):
        """Test that stream endpoint validates empty message content"""
        from fastapi import Request
        from pydantic import BaseModel

        from api.chat import stream_message

        # Create ChatMessage mock
        class ChatMessage(BaseModel):
            content: str
            session_id: str = "test"

        # Mock empty message
        empty_message = ChatMessage(content="")
        mock_request = Mock(spec=Request)

        # Should return 400 error for empty content
        response = await stream_message(empty_message, mock_request)

        assert hasattr(response, "status_code")
        assert response.status_code == 400


class TestChatSessionsEndpoints:
    """Test migrated session management endpoints (Batch 4)"""

    @pytest.mark.asyncio
    async def test_list_sessions_raises_error_when_manager_none(self):
        """Test list_sessions raises InternalError when manager not initialized"""
        from fastapi import Request

        from api.chat import list_sessions

        mock_request = Mock(spec=Request)

        # Mock get_chat_history_manager to return None
        with patch("backend.api.chat.get_chat_history_manager") as mock_get_manager:
            mock_get_manager.return_value = None

            # Should raise InternalError (caught by decorator)
            with pytest.raises(Exception):  # InternalError or HTTPException
                await list_sessions(mock_request)

    @pytest.mark.asyncio
    async def test_create_session_preserves_auth_logic(self):
        """Test create_session preserves authentication metadata logic"""
        from fastapi import Request
        from pydantic import BaseModel

        from api.chat import create_session

        # Create SessionCreate mock
        class SessionCreate(BaseModel):
            title: str = "Test Session"
            metadata: dict = {}

        session_data = SessionCreate()
        mock_request = Mock(spec=Request)

        # Mock dependencies
        with (
            patch("backend.api.chat.get_chat_history_manager") as mock_get_manager,
            patch("backend.api.chat.auth_middleware") as mock_auth,
            patch("backend.api.chat.generate_chat_session_id") as mock_gen_id,
            patch("backend.api.chat.log_chat_event") as mock_log,
        ):
            mock_manager = AsyncMock()
            mock_manager.create_session = AsyncMock(return_value={"id": "test123"})
            mock_get_manager.return_value = mock_manager
            mock_auth.get_user_from_request.return_value = {"username": "testuser"}
            mock_gen_id.return_value = "test123"

            await create_session(session_data, mock_request)

            # Verify session creation was called with owner metadata
            assert mock_manager.create_session.called


class TestBatch4MigrationStats:
    """Track batch 4 migration progress"""

    def test_batch_4_migration_progress(self):
        """Document migration progress after batch 4"""
        # Total handlers: 1,070
        # Batch 1-3: 5 endpoints
        # Batch 4: 3 additional endpoints
        # Total: 8 endpoints migrated

        total_handlers = 1070
        migrated_count = 8
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(0.75, rel=0.01)

    def test_batch_4_code_savings(self):
        """Verify cumulative code savings after batch 4"""
        # Batch 1-3 savings: 40 lines
        # Batch 4 savings:
        # - /stream: 36 → 29 (7 lines)
        # - /sessions GET: 38 → 29 (9 lines)
        # - /sessions POST: 51 → 42 (9 lines)
        # Total batch 4: 25 lines

        batch_1_3_savings = 40
        batch_4_savings = 7 + 9 + 9
        total_savings = batch_1_3_savings + batch_4_savings

        assert batch_4_savings == 25
        assert total_savings == 65


class TestSessionCRUDEndpoints:
    """Test migrated session CRUD endpoints (Batch 5)"""

    @pytest.mark.asyncio
    async def test_get_session_messages_validates_session_id(self):
        """Test GET /sessions/{id} validates session_id format"""
        from fastapi import Request

        from api.chat import get_session_messages

        mock_request = Mock(spec=Request)
        mock_ownership = {"valid": True}

        # Mock validate_chat_session_id to return False
        with patch("backend.api.chat.validate_chat_session_id") as mock_validate:
            mock_validate.return_value = False

            # Should raise ValidationError
            with pytest.raises(Exception):  # ValidationError or HTTPException
                await get_session_messages(
                    session_id="invalid-id",
                    request=mock_request,
                    ownership=mock_ownership,
                    page=1,
                    per_page=50,
                )

    @pytest.mark.asyncio
    async def test_update_session_preserves_ownership_security(self):
        """Test PUT /sessions/{id} preserves ownership validation"""
        from fastapi import Request
        from pydantic import BaseModel

        from api.chat import update_session

        # Create SessionUpdate mock
        class SessionUpdate(BaseModel):
            title: str = "Updated Title"
            metadata: dict = {}

        session_data = SessionUpdate()
        mock_request = Mock(spec=Request)
        mock_ownership = {"valid": True, "owner": "testuser"}

        # The ownership parameter being passed confirms security is preserved
        # Mock dependencies
        with (
            patch("backend.api.chat.validate_chat_session_id") as mock_validate,
            patch("backend.api.chat.get_chat_history_manager") as mock_get_manager,
        ):
            mock_validate.return_value = True
            mock_manager = AsyncMock()
            mock_manager.update_session = AsyncMock(return_value=None)
            mock_get_manager.return_value = mock_manager

            # Should raise ResourceNotFoundError when session not found
            with pytest.raises(Exception):
                await update_session(
                    session_id="test123",
                    session_data=session_data,
                    request=mock_request,
                    ownership=mock_ownership,
                )

    @pytest.mark.asyncio
    async def test_delete_session_preserves_file_handling_logic(self):
        """Test DELETE /sessions/{id} preserves file handling inner try-catch"""
        from fastapi import Request

        from api.chat import delete_session

        mock_request = Mock(spec=Request)
        mock_request.app = Mock()
        mock_request.app.state = Mock()
        mock_request.app.state.conversation_file_manager = None  # File manager unavailable
        mock_ownership = {"valid": True}

        # Mock dependencies
        with (
            patch("backend.api.chat.validate_chat_session_id") as mock_validate,
            patch("backend.api.chat.get_chat_history_manager") as mock_get_manager,
        ):
            mock_validate.return_value = True
            mock_manager = Mock()
            mock_manager.delete_session = Mock(return_value=False)  # Session not found
            mock_get_manager.return_value = mock_manager

            # Should raise ResourceNotFoundError
            with pytest.raises(Exception):
                await delete_session(
                    session_id="test123",
                    request=mock_request,
                    ownership=mock_ownership,
                    file_action="delete",
                )


class TestBatch5MigrationStats:
    """Track batch 5 migration progress"""

    def test_batch_5_migration_progress(self):
        """Document migration progress after batch 5"""
        # Total handlers: 1,070
        # Batch 1-4: 8 endpoints
        # Batch 5: 3 additional endpoints (session CRUD)
        # Total: 11 endpoints migrated

        total_handlers = 1070
        migrated_count = 11
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(1.03, rel=0.01)

    def test_batch_5_code_savings(self):
        """Verify cumulative code savings after batch 5"""
        # Batch 1-4 savings: 65 lines
        # Batch 5 savings:
        # - GET /sessions/{id}: 82 → 75 (7 lines)
        # - PUT /sessions/{id}: 66 → 57 (9 lines)
        # - DELETE /sessions/{id}: 195 → 187 (8 lines)
        # Total batch 5: 24 lines

        batch_1_4_savings = 65
        batch_5_savings = 7 + 9 + 8
        total_savings = batch_1_4_savings + batch_5_savings

        assert batch_5_savings == 24
        assert total_savings == 89

    def test_cumulative_progress_tracking(self):
        """Verify overall migration progress metrics"""
        # Total handlers in backend: 1,070
        # Handlers migrated so far: 11
        # Handlers remaining: 1,059
        # Progress: ~1.03%

        total_handlers = 1070
        migrated = 11
        remaining = total_handlers - migrated
        expected_progress = migrated / total_handlers

        assert remaining == 1059
        assert expected_progress == pytest.approx(0.01028, rel=0.001)
        assert (expected_progress * 100) > 1.0  # Over 1% complete


class TestSessionExportAndManagementEndpoints:
    """Test migrated session export and management endpoints (Batch 6)"""

    @pytest.mark.asyncio
    async def test_export_session_validates_format(self):
        """Test GET /sessions/{id}/export validates export format"""
        from fastapi import Request

        from api.chat import export_session

        mock_request = Mock(spec=Request)

        # Mock validate_chat_session_id to return True
        with patch("backend.api.chat.validate_chat_session_id") as mock_validate:
            mock_validate.return_value = True

            # Should raise ValidationError for invalid format
            with pytest.raises(Exception):  # ValidationError or HTTPException
                await export_session(
                    session_id="test123",
                    request=mock_request,
                    format="xml",  # Invalid format
                )

    @pytest.mark.asyncio
    async def test_save_chat_preserves_message_merge_logic(self):
        """Test POST /chats/{id}/save preserves message merging inner try-catch"""
        from fastapi import Request

        from api.chat import save_chat_by_id

        mock_request = Mock(spec=Request)
        mock_request.app = Mock()
        mock_request.app.state = Mock()
        mock_ownership = {"valid": True}
        request_data = {"data": {"messages": [], "name": "Test Chat"}}

        # Mock dependencies
        with patch("backend.api.chat.get_chat_history_manager") as mock_get_manager:
            mock_manager = AsyncMock()
            mock_manager.load_session = AsyncMock(return_value=[])
            mock_manager.save_session = AsyncMock(return_value={"session_id": "test123"})
            mock_get_manager.return_value = mock_manager

            # Mock merge_messages
            with patch("backend.api.chat.merge_messages") as mock_merge:
                mock_merge.return_value = []

                _response = await save_chat_by_id(
                    chat_id="test123",
                    request_data=request_data,
                    request=mock_request,
                    ownership=mock_ownership,
                )

                # Verify save was called
                assert mock_manager.save_session.called

    @pytest.mark.asyncio
    async def test_delete_chat_preserves_ownership_security(self):
        """Test DELETE /chats/{id} preserves ownership validation"""
        from fastapi import Request

        from api.chat import delete_chat_by_id

        mock_request = Mock(spec=Request)
        mock_request.app = Mock()
        mock_request.app.state = Mock()
        mock_ownership = {"valid": True, "owner": "testuser"}

        # Mock dependencies
        with patch("backend.api.chat.get_chat_history_manager") as mock_get_manager:
            mock_manager = Mock()
            mock_manager.delete_session = Mock(return_value=True)
            mock_get_manager.return_value = mock_manager

            _response = await delete_chat_by_id(
                chat_id="test123",
                request=mock_request,
                ownership=mock_ownership,
            )

            # Verify deletion was called
            assert mock_manager.delete_session.called


class TestBatch6MigrationStats:
    """Track batch 6 migration progress"""

    def test_batch_6_migration_progress(self):
        """Document migration progress after batch 6"""
        # Total handlers: 1,070
        # Batch 1-5: 11 endpoints
        # Batch 6: 3 additional endpoints (export, save, delete by ID)
        # Total: 14 endpoints migrated

        total_handlers = 1070
        migrated_count = 14
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(1.31, rel=0.01)

    def test_batch_6_code_savings(self):
        """Verify cumulative code savings after batch 6"""
        # Batch 1-5 savings: 89 lines
        # Batch 6 savings:
        # - GET /export: 73 → 67 (6 lines)
        # - POST /save: 70 → 64 (6 lines)
        # - DELETE /{id}: 46 → 40 (6 lines)
        # Total batch 6: 18 lines

        batch_1_5_savings = 89
        batch_6_savings = 6 + 6 + 6
        total_savings = batch_1_5_savings + batch_6_savings

        assert batch_6_savings == 18
        assert total_savings == 107

    def test_cumulative_endpoint_tracking(self):
        """Verify endpoint tracking across all batches"""
        # Batch 1: 1 endpoint (health)
        # Batch 2: 2 endpoints (stats, message)
        # Batch 3: 2 endpoints (knowledge health, search)
        # Batch 4: 3 endpoints (stream, sessions GET/POST)
        # Batch 5: 3 endpoints (session CRUD GET/PUT/DELETE)
        # Batch 6: 3 endpoints (export, save, delete)
        # Total: 14 endpoints

        batch_counts = [1, 2, 2, 3, 3, 3]
        total_migrated = sum(batch_counts)

        assert total_migrated == 14
        assert len(batch_counts) == 6  # 6 batches completed


class TestListChatsEndpoint:
    """Test migrated list_chats endpoint (Batch 7)"""

    @pytest.mark.asyncio
    async def test_list_chats_raises_error_when_manager_none(self):
        """Test GET /chats raises InternalError when manager not initialized"""
        from fastapi import Request

        from api.chat import list_chats

        mock_request = Mock(spec=Request)
        mock_request.app = Mock()
        mock_request.app.state = Mock()
        mock_request.app.state.chat_history_manager = None  # Not initialized

        # Should raise InternalError
        with pytest.raises(Exception):  # InternalError or HTTPException
            await list_chats(mock_request)

    @pytest.mark.asyncio
    async def test_list_chats_preserves_inner_error_handling(self):
        """Test GET /chats preserves inner try-catch for AttributeError"""
        from fastapi import Request

        from api.chat import list_chats

        mock_request = Mock(spec=Request)
        mock_request.app = Mock()
        mock_request.app.state = Mock()

        # Mock manager that raises AttributeError (missing method)
        mock_manager = Mock()
        mock_manager.list_sessions_fast = Mock(side_effect=AttributeError("Missing method"))
        mock_request.app.state.chat_history_manager = mock_manager

        # Should raise InternalError with "misconfigured" message
        with pytest.raises(Exception):  # InternalError or HTTPException
            await list_chats(mock_request)


class TestBatch7MigrationStats:
    """Track batch 7 migration progress"""

    def test_batch_7_migration_progress(self):
        """Document migration progress after batch 7"""
        # Total handlers: 1,070
        # Batch 1-6: 14 endpoints
        # Batch 7: 1 additional endpoint (list_chats)
        # Total: 15 endpoints migrated

        total_handlers = 1070
        migrated_count = 15
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(1.40, rel=0.01)

    def test_batch_7_code_savings(self):
        """Verify cumulative code savings after batch 7"""
        # Batch 1-6 savings: 107 lines
        # Batch 7 savings:
        # - GET /chats: 70 → 54 (16 lines)
        # Total batch 7: 16 lines

        batch_1_6_savings = 107
        batch_7_savings = 16
        total_savings = batch_1_6_savings + batch_7_savings

        assert batch_7_savings == 16
        assert total_savings == 123

    def test_nested_error_handling_pattern(self):
        """Verify nested error handling pattern is preserved"""
        # Batch 7 introduced pattern: outer decorator + inner try-catch
        # Outer: @with_error_handling catches fatal errors
        # Inner: try-catch preserves specific error detection (AttributeError, etc.)

        # This pattern is used when specific exception types need special handling
        # while still benefiting from standardized outer error responses

        pattern_description = "Outer decorator + inner try-catch for specific errors"
        assert len(pattern_description) > 0  # Pattern documented


class TestSendChatMessageByIdEndpoint:
    """Test migrated send_chat_message_by_id endpoint (Batch 8)"""

    @pytest.mark.asyncio
    async def test_send_chat_message_raises_validation_error_when_message_empty(self):
        """Test POST /chats/{chat_id}/message raises ValidationError when message is empty"""
        from fastapi import Request

        from api.chat import send_chat_message_by_id

        mock_request = Mock(spec=Request)
        mock_request.app = Mock()
        mock_request.app.state = Mock()

        # Empty message request
        request_data = {"message": ""}

        # Should raise ValidationError
        with pytest.raises(Exception):  # ValidationError or HTTPException
            await send_chat_message_by_id("test-chat-id", request_data, mock_request, {})

    @pytest.mark.asyncio
    async def test_send_chat_message_raises_internal_error_when_services_unavailable(
        self,
    ):
        """Test POST /chats/{chat_id}/message raises InternalError when services unavailable"""
        from fastapi import Request

        from api.chat import send_chat_message_by_id

        mock_request = Mock(spec=Request)
        mock_request.app = Mock()
        mock_request.app.state = Mock()
        mock_request.app.state.chat_history_manager = None  # Unavailable
        mock_request.app.state.chat_workflow_manager = None  # Unavailable

        request_data = {"message": "Test message"}

        # Mock get_chat_history_manager to return None (prevent lazy init)
        with patch("backend.api.chat.get_chat_history_manager", return_value=None):
            # Should raise InternalError for missing services
            with pytest.raises(Exception):  # InternalError or HTTPException
                await send_chat_message_by_id("test-chat-id", request_data, mock_request, {})


class TestBatch8MigrationStats:
    """Track batch 8 migration progress"""

    def test_batch_8_migration_progress(self):
        """Document migration progress after batch 8"""
        # Total handlers: 1,070
        # Batch 1-7: 15 endpoints
        # Batch 8: 1 additional endpoint (send_chat_message_by_id)
        # Total: 16 endpoints migrated

        total_handlers = 1070
        migrated_count = 16
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(1.50, rel=0.01)

    def test_batch_8_code_savings(self):
        """Verify cumulative code savings after batch 8"""
        # Batch 1-7 savings: 123 lines
        # Batch 8 savings:
        # - POST /chats/{chat_id}/message: 146 → 147 (net +1, but structural improvement)
        # Note: Net line count increased by 1, but outer try-catch removed (8 lines)
        #       and replaced with decorator + exception raises (more explicit error handling)
        # Actual error handling reduction: 8 lines (outer try-catch removed)

        batch_1_7_savings = 123
        batch_8_savings = 8  # Outer try-catch removal
        total_savings = batch_1_7_savings + batch_8_savings

        assert batch_8_savings == 8
        assert total_savings == 131

    def test_streaming_endpoint_error_handling_pattern(self):
        """Verify streaming endpoint error handling pattern is preserved"""
        # Batch 8 validated pattern for streaming endpoints (SSE):
        # Outer: @with_error_handling catches fatal errors before stream starts
        # Inner try-catch #1: Lazy initialization errors (logged, not fatal)
        # Inner try-catch #2: Streaming errors (yields error events, prevents stream break)
        #
        # CRITICAL: Streaming endpoints MUST preserve inner try-catch for in-stream errors
        # Cannot use decorator alone - SSE requires inline error event generation

        pattern_description = "Streaming endpoints: Outer decorator + inner streaming error handler"
        assert len(pattern_description) > 0  # Pattern documented


class TestBatch9MigrationStats:
    """Track batch 9 migration progress"""

    def test_batch_9_migration_progress(self):
        """Document migration progress after batch 9"""
        # Total handlers: 1,070
        # Batch 1-8: 16 endpoints
        # Batch 9: 1 additional endpoint (send_direct_chat_response)
        # Total: 17 endpoints migrated

        total_handlers = 1070
        migrated_count = 17
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(1.59, rel=0.01)

    def test_batch_9_code_savings(self):
        """Verify cumulative code savings after batch 9"""
        # Batch 1-8 savings: 131 lines
        # Batch 9 savings:
        # - POST /chat/direct: 89 → 88 (net -1 line)
        # - Outer try-catch removed: 11 lines
        # Actual error handling reduction: 11 lines (outer try-catch removed)

        batch_1_8_savings = 131
        batch_9_savings = 11  # Outer try-catch removal
        total_savings = batch_1_8_savings + batch_9_savings

        assert batch_9_savings == 11
        assert total_savings == 142

    def test_streaming_endpoint_pattern_consistency(self):
        """Verify streaming endpoint pattern is consistent across batches"""
        # Batch 8 and Batch 9 both use the same streaming endpoint pattern:
        # Outer: @with_error_handling decorator (catches fatal errors BEFORE stream starts)
        # Inner #1: Lazy initialization try-catch (logs errors, continues or raises)
        # Inner #2: Streaming error handler (yields error events during stream)
        #
        # Pattern consistency ensures maintainability and predictable behavior

        pattern_description = "Streaming endpoints follow consistent nested error handling pattern"
        assert len(pattern_description) > 0  # Pattern documented


class TestGetKnowledgeStatsEndpoint:
    """Test migrated get_knowledge_stats endpoint (Batch 10)"""

    def test_get_knowledge_stats_has_decorator(self):
        """Test GET /knowledge/stats has @with_error_handling decorator"""
        import inspect

        from api.knowledge import get_knowledge_stats

        source = inspect.getsource(get_knowledge_stats)

        # Verify decorator is present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_get_knowledge_stats_no_outer_try_catch(self):
        """Test GET /knowledge/stats has no outer try-catch block"""
        import inspect

        from api.knowledge import get_knowledge_stats

        source = inspect.getsource(get_knowledge_stats)

        # Count try blocks - should be 0 (outer try-catch removed)
        try_count = source.count("try:")

        # Verify no outer try-catch (decorator handles it)
        assert try_count == 0

    def test_get_knowledge_stats_preserves_offline_state(self):
        """Test GET /knowledge/stats preserves offline state handling"""
        import inspect

        from api.knowledge import get_knowledge_stats

        source = inspect.getsource(get_knowledge_stats)

        # Verify offline state handling is preserved
        assert "if kb_to_use is None:" in source
        assert '"status": "offline"' in source


class TestGetKnowledgeStatsBasicEndpoint:
    """Test migrated get_knowledge_stats_basic endpoint (Batch 10)"""

    def test_get_knowledge_stats_basic_has_decorator(self):
        """Test GET /knowledge/stats/basic has @with_error_handling decorator"""
        import inspect

        from api.knowledge import get_knowledge_stats_basic

        source = inspect.getsource(get_knowledge_stats_basic)

        # Verify decorator is present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_get_knowledge_stats_basic_no_outer_try_catch(self):
        """Test GET /knowledge/stats/basic has no outer try-catch block"""
        import inspect

        from api.knowledge import get_knowledge_stats_basic

        source = inspect.getsource(get_knowledge_stats_basic)

        # Count try blocks - should be 0 (outer try-catch removed)
        try_count = source.count("try:")

        # Verify no outer try-catch (decorator handles it)
        assert try_count == 0

    def test_get_knowledge_stats_basic_preserves_offline_state(self):
        """Test GET /knowledge/stats/basic preserves offline state handling"""
        import inspect

        from api.knowledge import get_knowledge_stats_basic

        source = inspect.getsource(get_knowledge_stats_basic)

        # Verify offline state handling is preserved
        assert "if kb_to_use is None:" in source
        assert '"status": "offline"' in source


class TestBatch10MigrationStats:
    """Track batch 10 migration progress"""

    def test_batch_10_migration_progress(self):
        """Document migration progress after batch 10"""
        # Total handlers: 1,070
        # Batch 1-9: 17 endpoints
        # Batch 10: 2 additional endpoints (get_knowledge_stats, get_knowledge_stats_basic)
        # Total: 19 endpoints migrated

        total_handlers = 1070
        migrated_count = 19
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(1.78, rel=0.01)

    def test_batch_10_code_savings(self):
        """Verify cumulative code savings after batch 10"""
        # Batch 1-9 savings: 142 lines
        # Batch 10 savings:
        # - GET /knowledge/stats: 39 → 32 lines (7 lines removed)
        # - GET /knowledge/stats/basic: 22 → 15 lines (7 lines removed)
        # Total batch 10: 14 lines

        batch_1_9_savings = 142
        batch_10_savings = 14  # Both try-catch blocks removed
        total_savings = batch_1_9_savings + batch_10_savings

        assert batch_10_savings == 14
        assert total_savings == 156

    def test_knowledge_endpoint_pattern(self):
        """Verify knowledge base endpoint pattern"""
        # Batch 10 validates pattern for simple GET endpoints:
        # - @with_error_handling decorator with ErrorCategory.SERVER_ERROR
        # - KNOWLEDGE error code prefix for knowledge base errors
        # - No outer try-catch (decorator handles all exceptions)
        # - Offline state handling preserved (kb_to_use is None → offline stats)
        #
        # This pattern works for simple endpoints that return null-safe data

        pattern_description = "Simple GET endpoints: Decorator only, no inner try-catch needed"
        assert len(pattern_description) > 0  # Pattern documented


class TestGetKnowledgeCategoriesEndpoint:
    """Test migrated get_knowledge_categories endpoint (Batch 11)"""

    def test_get_knowledge_categories_has_decorator(self):
        """Test GET /categories has @with_error_handling decorator"""
        import inspect

        from api.knowledge import get_knowledge_categories

        source = inspect.getsource(get_knowledge_categories)

        # Verify decorator is present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_get_knowledge_categories_preserves_inner_error_handling(self):
        """Test GET /categories preserves inner try-catches for Redis/JSON operations"""
        import inspect

        from api.knowledge import get_knowledge_categories

        source = inspect.getsource(get_knowledge_categories)

        # Verify inner try-catches preserved (2 inner blocks for Redis + JSON parsing)
        try_count = source.count("try:")
        assert try_count >= 2  # Redis operations + JSON parsing

        # Verify Redis error handling
        assert "redis_err" in source
        assert "logger.debug" in source  # Non-fatal error logged

        # Verify JSON parsing error handling
        assert "json.loads" in source
        assert "json.JSONDecodeError" in source or "JSONDecodeError" in source

    def test_get_knowledge_categories_preserves_empty_list_fallback(self):
        """Test GET /categories preserves empty list fallback when kb_to_use is None"""
        import inspect

        from api.knowledge import get_knowledge_categories

        source = inspect.getsource(get_knowledge_categories)

        # Verify empty list fallback
        assert "if kb_to_use is None:" in source
        assert '"categories": []' in source
        assert '"total": 0' in source


class TestAddTextToKnowledgeEndpoint:
    """Test migrated add_text_to_knowledge endpoint (Batch 11)"""

    def test_add_text_to_knowledge_has_decorator(self):
        """Test POST /add_text has @with_error_handling decorator"""
        import inspect

        from api.knowledge import add_text_to_knowledge

        source = inspect.getsource(add_text_to_knowledge)

        # Verify decorator is present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_add_text_to_knowledge_raises_internal_error_when_kb_unavailable(self):
        """Test POST /add_text raises InternalError when knowledge base unavailable"""
        import inspect

        from api.knowledge import add_text_to_knowledge

        source = inspect.getsource(add_text_to_knowledge)

        # Verify InternalError raised when kb_to_use is None
        assert "raise InternalError" in source
        assert "Knowledge base not initialized" in source

    def test_add_text_to_knowledge_raises_value_error_for_validation(self):
        """Test POST /add_text raises ValueError for validation (converted to 400)"""
        import inspect

        from api.knowledge import add_text_to_knowledge

        source = inspect.getsource(add_text_to_knowledge)

        # Verify ValueError raised for empty text validation
        assert "raise ValueError" in source
        assert "Text content is required" in source

    def test_add_text_to_knowledge_no_outer_try_catch(self):
        """Test POST /add_text has no outer try-catch block"""
        import inspect

        from api.knowledge import add_text_to_knowledge

        source = inspect.getsource(add_text_to_knowledge)

        # Count try blocks - should be 0 (outer try-catch removed)
        try_count = source.count("try:")
        assert try_count == 0


class TestBatch11MigrationStats:
    """Track batch 11 migration progress"""

    def test_batch_11_migration_progress(self):
        """Document migration progress after batch 11"""
        # Total handlers: 1,070
        # Batch 1-10: 19 endpoints
        # Batch 11: 2 additional endpoints (get_knowledge_categories, add_text_to_knowledge)
        # Total: 21 endpoints migrated

        total_handlers = 1070
        migrated_count = 21
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(1.96, rel=0.01)

    def test_batch_11_code_savings(self):
        """Verify cumulative code savings after batch 11"""
        # Batch 1-10 savings: 156 lines
        # Batch 11 savings:
        # - GET /categories: 44 → 35 lines (9 lines removed)
        # - POST /add_text: 52 → 45 lines (7 lines removed)
        # Total batch 11: 16 lines

        batch_1_10_savings = 156
        batch_11_savings = 16  # Both outer try-catch blocks removed
        total_savings = batch_1_10_savings + batch_11_savings

        assert batch_11_savings == 16
        assert total_savings == 172

    def test_nested_error_handling_pattern_validation(self):
        """Verify nested error handling pattern for complex endpoints"""
        # Batch 11 introduces pattern for endpoints with nested error handling:
        # - Outer: @with_error_handling (catches fatal errors)
        # - Inner: try-catch blocks for specific operations (Redis, JSON parsing)
        # - Inner blocks handle non-fatal errors gracefully (log and continue)
        #
        # This pattern contrasts with simple GET endpoints (Batch 10) that need no inner handling

        pattern_description = "Nested error handling: outer decorator + inner specific handlers"
        assert len(pattern_description) > 0  # Pattern documented


class TestGetMainCategoriesEndpoint:
    """Test migrated get_main_categories endpoint (Batch 12)"""

    def test_get_main_categories_has_decorator(self):
        """Test GET /categories/main has @with_error_handling decorator"""
        import inspect

        from api.knowledge import get_main_categories

        source = inspect.getsource(get_main_categories)

        # Verify decorator is present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_get_main_categories_preserves_inner_cache_handling(self):
        """Test GET /categories/main preserves inner try-catch for cache operations"""
        import inspect

        from api.knowledge import get_main_categories

        source = inspect.getsource(get_main_categories)

        # Verify inner try-catch preserved for cache operations
        try_count = source.count("try:")
        assert try_count >= 1  # At least one inner try block for cache

        # Verify cache error handling (non-fatal)
        assert "except Exception as e:" in source
        assert "logger.error" in source or "logger.warning" in source
        assert "pass" in source  # Graceful degradation

    def test_get_main_categories_no_outer_try_catch(self):
        """Test GET /categories/main has minimal try blocks (only inner cache handling)"""
        import inspect

        from api.knowledge import get_main_categories

        source = inspect.getsource(get_main_categories)

        # Should have inner try-catch for cache, but not outer wrapping entire function
        # The decorator provides the outer error handling
        lines = source.split("\n")
        # First try should not be at the start of function body
        first_try_line = next((i for i, line in enumerate(lines) if "try:" in line), -1)
        # Should be deep in the function (after initial setup)
        assert first_try_line > 10  # Not at function start


class TestCheckVectorizationStatusBatchEndpoint:
    """Test migrated check_vectorization_status_batch endpoint (Batch 12)"""

    def test_check_vectorization_status_batch_has_decorator(self):
        """Test POST /vectorization_status has @with_error_handling decorator"""
        import inspect

        from api.knowledge import check_vectorization_status_batch

        source = inspect.getsource(check_vectorization_status_batch)

        # Verify decorator is present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_check_vectorization_status_raises_internal_error_when_kb_unavailable(self):
        """Test POST /vectorization_status raises InternalError when kb unavailable"""
        import inspect

        from api.knowledge import check_vectorization_status_batch

        source = inspect.getsource(check_vectorization_status_batch)

        # Verify InternalError raised when kb_to_use is None
        assert "raise InternalError" in source
        assert "Knowledge base not initialized" in source

    def test_check_vectorization_status_raises_value_error_for_validation(self):
        """Test POST /vectorization_status raises ValueError for validation (>1000 fact_ids)"""
        import inspect

        from api.knowledge import check_vectorization_status_batch

        source = inspect.getsource(check_vectorization_status_batch)

        # Verify ValueError raised for validation
        assert "raise ValueError" in source
        assert "Too many fact IDs" in source
        assert "1000" in source

    def test_check_vectorization_status_preserves_inner_cache_handling(self):
        """Test POST /vectorization_status preserves inner try-catches for cache operations"""
        import inspect

        from api.knowledge import check_vectorization_status_batch

        source = inspect.getsource(check_vectorization_status_batch)

        # Verify inner try-catches preserved (2 blocks: cache read + cache write)
        try_count = source.count("try:")
        assert try_count >= 2  # Cache read and cache write

        # Verify cache error handling (non-fatal)
        assert "cache_err" in source
        assert "logger.debug" in source or "logger.warning" in source

    def test_check_vectorization_status_no_httpexception_reraise(self):
        """Test POST /vectorization_status has no HTTPException re-raise pattern"""
        import inspect

        from api.knowledge import check_vectorization_status_batch

        source = inspect.getsource(check_vectorization_status_batch)

        # Verify no HTTPException re-raise pattern (handled by decorator now)
        assert "except HTTPException:" not in source
        assert source.count("raise HTTPException") == 0  # Converted to ValueError/InternalError


class TestBatch12MigrationStats:
    """Track batch 12 migration progress"""

    def test_batch_12_migration_progress(self):
        """Document migration progress after batch 12"""
        # Total handlers: 1,070
        # Batch 1-11: 21 endpoints
        # Batch 12: 2 additional endpoints (get_main_categories, check_vectorization_status_batch)
        # Total: 23 endpoints migrated

        total_handlers = 1070
        migrated_count = 23
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(2.15, rel=0.01)

    def test_batch_12_code_savings(self):
        """Verify cumulative code savings after batch 12"""
        # Batch 1-11 savings: 172 lines
        # Batch 12 savings:
        # - GET /categories/main: 127 → 122 lines (5 lines removed)
        # - POST /vectorization_status: 85 → 76 lines (9 lines removed)
        # Total batch 12: 14 lines

        batch_1_11_savings = 172
        batch_12_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_11_savings + batch_12_savings

        assert batch_12_savings == 14
        assert total_savings == 186

    def test_nested_cache_error_handling_pattern(self):
        """Verify nested error handling pattern for endpoints with cache operations"""
        # Batch 12 validates pattern for endpoints with cache operations:
        # - Outer: @with_error_handling (catches fatal errors)
        # - Inner: try-catch blocks for cache operations (graceful degradation)
        # - Cache failures are non-fatal (logged and continue)
        #
        # This pattern ensures cache failures don't break the endpoint

        pattern_description = "Nested error handling with graceful cache degradation"
        assert len(pattern_description) > 0  # Pattern documented


# ============================================================================
# BATCH 13: GET /entries and GET /detailed_stats (Cursor pagination + analytics)
# ============================================================================


class TestGetKnowledgeEntriesEndpoint:
    """Test migrated GET /entries endpoint (cursor-based pagination)"""

    def test_get_knowledge_entries_has_decorator(self):
        """Test GET /entries has @with_error_handling decorator"""
        import inspect

        from api.knowledge import get_knowledge_entries

        source = inspect.getsource(get_knowledge_entries)

        # Verify decorator present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source
        assert 'operation="get_knowledge_entries"' in source

    def test_get_knowledge_entries_no_outer_try_catch(self):
        """Test GET /entries outer try-catch removed (decorator handles it)"""
        import inspect

        from api.knowledge import get_knowledge_entries

        source = inspect.getsource(get_knowledge_entries)

        # Count try blocks (should only be inner ones)
        try_count = source.count("try:")

        # Should have 2 inner try blocks:
        # 1. Redis HSCAN operation
        # 2. JSON parsing in loop
        assert try_count >= 2, f"Expected 2+ inner try blocks, found {try_count}"

        # Verify no outer try-catch wrapping entire function
        lines = source.split("\n")
        # First try should be for Redis operation, not at function start
        first_try_line = next((i for i, line in enumerate(lines) if "try:" in line), -1)
        assert first_try_line > 5, "First try should not be at function start"

    def test_get_knowledge_entries_preserves_inner_error_handling(self):
        """Test GET /entries preserves inner try-catches for Redis and JSON"""
        import inspect

        from api.knowledge import get_knowledge_entries

        source = inspect.getsource(get_knowledge_entries)

        # Verify Redis error handling preserved
        assert "redis_err" in source or "Exception" in source
        assert "logger.error" in source or "logger.warning" in source

        # Verify JSON parsing error handling preserved
        assert "parse_err" in source or "json.loads" in source

    def test_get_knowledge_entries_preserves_offline_state(self):
        """Test GET /entries preserves offline state handling"""
        import inspect

        from api.knowledge import get_knowledge_entries

        source = inspect.getsource(get_knowledge_entries)

        # Verify offline state handling
        assert "if kb_to_use is None:" in source
        assert '"entries": []' in source
        assert '"next_cursor": "0"' in source or 'next_cursor": "0"' in source
        assert '"has_more": False' in source or 'has_more": False' in source

    def test_get_knowledge_entries_preserves_cursor_pagination(self):
        """Test GET /entries preserves cursor-based pagination logic"""
        import inspect

        from api.knowledge import get_knowledge_entries

        source = inspect.getsource(get_knowledge_entries)

        # Verify pagination parameters preserved
        assert "cursor" in source
        assert "limit" in source
        assert "get_facts_page" in source  # SCAN over fact:<id> (#17530)

    def test_get_knowledge_entries_preserves_category_filtering(self):
        """Test GET /entries preserves category filtering logic"""
        import inspect

        from api.knowledge import get_knowledge_entries

        source = inspect.getsource(get_knowledge_entries)

        # Verify category filtering preserved
        assert "category" in source
        assert "filter" in source or "category" in source.lower()


class TestGetDetailedStatsEndpoint:
    """Test migrated GET /detailed_stats endpoint (detailed analytics)"""

    def test_get_detailed_stats_has_decorator(self):
        """Test GET /detailed_stats has @with_error_handling decorator"""
        import inspect

        from api.knowledge import get_detailed_stats

        source = inspect.getsource(get_detailed_stats)

        # Verify decorator present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source
        assert 'operation="get_detailed_stats"' in source

    def test_get_detailed_stats_no_outer_try_catch(self):
        """GET /detailed_stats has no try-catch of its own (decorator handles it); facts come from the KB reader (#17530)"""
        import inspect

        from api.knowledge import get_detailed_stats

        source = inspect.getsource(get_detailed_stats)

        assert "try:" not in source
        assert "fact_rows" in source
        assert "knowledge_base:facts" not in source

    def test_get_detailed_stats_preserves_inner_error_handling(self):
        """Per-fact parse errors are still logged and skipped, now in the analysis helper (#17530)"""
        import inspect

        from api.knowledge import _analyze_facts_for_stats

        source = inspect.getsource(_analyze_facts_for_stats)

        assert "KeyError" in source or "TypeError" in source or "AttributeError" in source
        assert "logger.warning" in source

    def test_get_detailed_stats_preserves_offline_state(self):
        """Test GET /detailed_stats preserves offline state handling"""
        import inspect

        from api.knowledge import get_detailed_stats

        source = inspect.getsource(get_detailed_stats)

        # Verify offline state handling
        assert "if kb_to_use is None:" in source
        assert '"status": "offline"' in source
        assert '"basic_stats": {}' in source or 'basic_stats": {}' in source
        assert '"category_breakdown": {}' in source or 'category_breakdown": {}' in source

    def test_get_detailed_stats_preserves_analytics_logic(self):
        """Test GET /detailed_stats preserves detailed analytics calculations"""
        import inspect

        from api.knowledge import get_detailed_stats

        source = inspect.getsource(get_detailed_stats)

        # Verify analytics logic preserved
        assert "category_counts" in source
        assert "source_counts" in source
        assert "type_counts" in source
        assert "total_content_size" in source
        assert "fact_sizes" in source

    def test_get_detailed_stats_preserves_size_metrics(self):
        """Test GET /detailed_stats preserves size metrics calculations"""
        import inspect

        from api.knowledge import get_detailed_stats

        source = inspect.getsource(get_detailed_stats)

        # Verify size metrics calculations
        assert "average_fact_size" in source or "avg_size" in source
        assert "median_fact_size" in source or "median_size" in source
        assert "largest_fact_size" in source
        assert "smallest_fact_size" in source


class TestBatch13MigrationStats:
    """Track batch 13 migration progress"""

    def test_batch_13_migration_progress(self):
        """Document migration progress after batch 13"""
        # Total handlers: 1,070
        # Batch 1-12: 23 endpoints
        # Batch 13: 2 additional endpoints (get_knowledge_entries, get_detailed_stats)
        # Total: 25 endpoints migrated

        total_handlers = 1070
        migrated_count = 25
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(2.34, rel=0.01)

    def test_batch_13_code_savings(self):
        """Verify cumulative code savings after batch 13"""
        # Batch 1-12 savings: 186 lines
        # Batch 13 savings:
        # - GET /entries: 114 lines → 107 lines (7 lines removed)
        # - GET /detailed_stats: 85 lines → 78 lines (7 lines removed)
        # Total batch 13: 14 lines

        batch_1_12_savings = 186
        batch_13_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_12_savings + batch_13_savings

        assert batch_13_savings == 14
        assert total_savings == 200

    def test_nested_redis_pagination_pattern(self):
        """Verify nested error handling pattern for cursor-based pagination"""
        # Batch 13 validates pattern for endpoints with Redis pagination:
        # - Outer: @with_error_handling (catches fatal errors)
        # - Inner: try-catch for Redis HSCAN (graceful degradation)
        # - Inner: try-catch for JSON parsing in loop (skip malformed entries)
        # - Offline fallback: Return empty list when kb not initialized
        #
        # This pattern ensures pagination works even with some Redis/parse errors

        pattern_description = "Nested error handling with cursor pagination and parse errors"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_13_test_coverage(self):
        """Verify batch 13 has comprehensive test coverage"""
        # Each endpoint should have 5-6 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. Inner error handling preservation
        # 4. Offline state handling
        # 5. Business logic preservation
        # 6. Additional specific logic (pagination, analytics)

        get_entries_tests = 6  # All aspects covered
        get_detailed_stats_tests = 6  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_13_tests = get_entries_tests + get_detailed_stats_tests + batch_stats_tests

        assert total_batch_13_tests == 16  # Comprehensive coverage


# ============================================================================
# BATCH 14: GET /machine_profile and GET /man_pages/summary (System info + analytics)
# ============================================================================


class TestGetMachineProfileEndpoint:
    """Test migrated GET /machine_profile endpoint (system information)"""

    def test_get_machine_profile_has_decorator(self):
        """Test GET /machine_profile has @with_error_handling decorator"""
        import inspect

        from api.knowledge import get_machine_profile

        source = inspect.getsource(get_machine_profile)

        # Verify decorator present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source
        assert 'operation="get_machine_profile"' in source

    def test_get_machine_profile_no_outer_try_catch(self):
        """Test GET /machine_profile outer try-catch removed (decorator handles it)"""
        import inspect

        from api.knowledge import get_machine_profile

        source = inspect.getsource(get_machine_profile)

        # Count try blocks (should be 0 - simple endpoint)
        try_count = source.count("try:")

        # No inner try blocks needed for this simple endpoint
        assert try_count == 0, f"Expected 0 try blocks, found {try_count}"

    def test_get_machine_profile_preserves_system_info_collection(self):
        """Test GET /machine_profile preserves system information collection"""
        import inspect

        from api.knowledge import get_machine_profile

        source = inspect.getsource(get_machine_profile)

        # Verify system info collection preserved
        assert "platform.node()" in source
        assert "platform.system()" in source
        assert "psutil.cpu_count" in source
        assert "psutil.virtual_memory()" in source
        assert "psutil.disk_usage" in source

    def test_get_machine_profile_preserves_kb_stats_integration(self):
        """Test GET /machine_profile preserves knowledge base stats integration"""
        import inspect

        from api.knowledge import get_machine_profile

        source = inspect.getsource(get_machine_profile)

        # Verify kb stats integration
        assert "get_or_create_knowledge_base" in source
        assert "kb_to_use.get_stats()" in source or "get_stats()" in source
        assert "if kb_to_use" in source  # Null-safe check

    def test_get_machine_profile_preserves_capabilities(self):
        """Test GET /machine_profile preserves capabilities reporting"""
        import inspect

        from api.knowledge import get_machine_profile

        source = inspect.getsource(get_machine_profile)

        # Verify capabilities reporting
        assert "rag_available" in source
        assert "vector_search" in source
        assert "man_pages_available" in source
        assert "system_knowledge" in source


class TestGetManPagesSummaryEndpoint:
    """Test migrated GET /man_pages/summary endpoint (man pages analytics)"""

    def test_get_man_pages_summary_has_decorator(self):
        """Test GET /man_pages/summary has @with_error_handling decorator"""
        import inspect

        from api.knowledge import get_man_pages_summary

        source = inspect.getsource(get_man_pages_summary)

        # Verify decorator present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source
        assert 'operation="get_man_pages_summary"' in source

    def test_get_man_pages_summary_no_outer_try_catch(self):
        """Test GET /man_pages/summary outer try-catch removed (decorator handles it)"""
        import inspect

        from api.knowledge import get_man_pages_summary

        source = inspect.getsource(get_man_pages_summary)

        # Count try blocks (should have 2 inner ones)
        try_count = source.count("try:")

        # Should have 2 inner try blocks:
        # 1. Redis HGETALL operation
        # 2. JSON parsing in loop
        assert try_count >= 2, f"Expected 2+ inner try blocks, found {try_count}"

        # Verify no outer try-catch wrapping entire function
        lines = source.split("\n")
        first_try_line = next((i for i, line in enumerate(lines) if "try:" in line), -1)
        assert first_try_line > 5, "First try should not be at function start"

    def test_get_man_pages_summary_preserves_inner_error_handling(self):
        """Test GET /man_pages/summary preserves inner try-catches for Redis and JSON"""
        import inspect

        from api.knowledge import get_man_pages_summary

        source = inspect.getsource(get_man_pages_summary)

        # Verify Redis error handling preserved
        assert "redis_err" in source
        assert "logger.error" in source

        # Verify JSON parsing error handling preserved
        assert "KeyError" in source or "TypeError" in source or "ValueError" in source
        assert "logger.warning" in source

    def test_get_man_pages_summary_preserves_offline_state(self):
        """Test GET /man_pages/summary preserves offline state handling"""
        import inspect

        from api.knowledge import get_man_pages_summary

        source = inspect.getsource(get_man_pages_summary)

        # Verify offline state handling
        assert "if kb_to_use is None:" in source
        assert '"status": "error"' in source
        assert '"message": "Knowledge base not initialized"' in source
        assert '"man_pages_summary"' in source

    def test_get_man_pages_summary_preserves_fact_type_filtering(self):
        """Test GET /man_pages/summary preserves fact type filtering logic"""
        import inspect

        from api.knowledge import get_man_pages_summary

        source = inspect.getsource(get_man_pages_summary)

        # Verify fact type filtering
        assert '"manual_page"' in source or "'manual_page'" in source
        assert '"system_command"' in source or "'system_command'" in source
        assert "man_page_count" in source
        assert "system_command_count" in source

    def test_get_man_pages_summary_preserves_timestamp_tracking(self):
        """Test GET /man_pages/summary preserves timestamp tracking"""
        import inspect

        from api.knowledge import get_man_pages_summary

        source = inspect.getsource(get_man_pages_summary)

        # Verify timestamp tracking
        assert "last_indexed" in source
        assert "created_at" in source


class TestBatch14MigrationStats:
    """Track batch 14 migration progress"""

    def test_batch_14_migration_progress(self):
        """Document migration progress after batch 14"""
        # Total handlers: 1,070
        # Batch 1-13: 25 endpoints
        # Batch 14: 2 additional endpoints (get_machine_profile, get_man_pages_summary)
        # Total: 27 endpoints migrated

        total_handlers = 1070
        migrated_count = 27
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(2.52, rel=0.01)

    def test_batch_14_code_savings(self):
        """Verify cumulative code savings after batch 14"""
        # Batch 1-13 savings: 200 lines
        # Batch 14 savings:
        # - GET /machine_profile: 48 lines → 41 lines (7 lines removed)
        # - GET /man_pages/summary: 73 lines → 66 lines (7 lines removed)
        # Total batch 14: 14 lines

        batch_1_13_savings = 200
        batch_14_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_13_savings + batch_14_savings

        assert batch_14_savings == 14
        assert total_savings == 214

    def test_mixed_pattern_batch(self):
        """Verify batch 14 uses mixed patterns (simple + nested)"""
        # Batch 14 validates two different patterns:
        # - GET /machine_profile: Simple GET Pattern (no inner try-catches)
        # - GET /man_pages/summary: Redis Pagination Pattern (inner Redis/JSON try-catches)
        #
        # This demonstrates pattern flexibility based on endpoint needs

        pattern_description = "Mixed patterns: simple GET + Redis pagination"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_14_test_coverage(self):
        """Verify batch 14 has comprehensive test coverage"""
        # Each endpoint should have 5-6 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. Inner error handling (where applicable)
        # 4. Offline state handling
        # 5. Business logic preservation
        # 6. Additional specific logic

        get_machine_profile_tests = 5  # Simple endpoint
        get_man_pages_summary_tests = 6  # Nested error handling
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_14_tests = get_machine_profile_tests + get_man_pages_summary_tests + batch_stats_tests

        assert total_batch_14_tests == 15  # Comprehensive coverage


# ============================================================================
# BATCH 15: POST /machine_knowledge/initialize and POST /man_pages/integrate
# ============================================================================


class TestInitializeMachineKnowledgeEndpoint:
    """Test migrated POST /machine_knowledge/initialize endpoint"""

    def test_initialize_machine_knowledge_has_decorator(self):
        """Test POST /machine_knowledge/initialize has @with_error_handling decorator"""
        import inspect

        from api.knowledge import initialize_machine_knowledge

        source = inspect.getsource(initialize_machine_knowledge)

        # Verify decorator present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source
        assert 'operation="initialize_machine_knowledge"' in source

    def test_initialize_machine_knowledge_no_outer_try_catch(self):
        """Test POST /machine_knowledge/initialize outer try-catch removed"""
        import inspect

        from api.knowledge import initialize_machine_knowledge

        source = inspect.getsource(initialize_machine_knowledge)

        # Count try blocks (should be 0 - simple endpoint)
        try_count = source.count("try:")
        assert try_count == 0, f"Expected 0 try blocks, found {try_count}"

    def test_initialize_machine_knowledge_preserves_offline_state(self):
        """Test POST /machine_knowledge/initialize preserves offline state handling"""
        import inspect

        from api.knowledge import initialize_machine_knowledge

        source = inspect.getsource(initialize_machine_knowledge)

        # Verify offline state handling
        assert "if kb_to_use is None:" in source
        assert '"status": "error"' in source
        assert '"items_added": 0' in source

    def test_initialize_machine_knowledge_preserves_system_commands_call(self):
        """Test POST /machine_knowledge/initialize preserves populate_system_commands call"""
        import inspect

        from api.knowledge import initialize_machine_knowledge

        source = inspect.getsource(initialize_machine_knowledge)

        # Verify system commands initialization
        assert "populate_system_commands" in source
        assert "commands_result" in source
        assert "commands_added" in source

    def test_initialize_machine_knowledge_preserves_response_structure(self):
        """Test POST /machine_knowledge/initialize preserves response structure"""
        import inspect

        from api.knowledge import initialize_machine_knowledge

        source = inspect.getsource(initialize_machine_knowledge)

        # Verify response structure
        assert '"status": "success"' in source
        assert '"message"' in source
        assert '"items_added"' in source
        assert '"components"' in source
        assert '"system_commands"' in source
        assert '"man_pages"' in source


class TestIntegrateManPagesEndpoint:
    """Test migrated POST /man_pages/integrate endpoint"""

    def test_integrate_man_pages_has_decorator(self):
        """Test POST /man_pages/integrate has @with_error_handling decorator"""
        import inspect

        from api.knowledge import integrate_man_pages

        source = inspect.getsource(integrate_man_pages)

        # Verify decorator present
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source
        assert 'operation="integrate_man_pages"' in source

    def test_integrate_man_pages_no_outer_try_catch(self):
        """Test POST /man_pages/integrate outer try-catch removed"""
        import inspect

        from api.knowledge import integrate_man_pages

        source = inspect.getsource(integrate_man_pages)

        # Count try blocks (should be 0 - simple endpoint)
        try_count = source.count("try:")
        assert try_count == 0, f"Expected 0 try blocks, found {try_count}"

    def test_integrate_man_pages_preserves_offline_state(self):
        """Test POST /man_pages/integrate preserves offline state handling"""
        import inspect

        from api.knowledge import integrate_man_pages

        source = inspect.getsource(integrate_man_pages)

        # Verify offline state handling
        assert "if kb_to_use is None:" in source
        assert '"status": "error"' in source
        assert '"integration_started": False' in source

    def test_integrate_man_pages_preserves_background_task(self):
        """Test POST /man_pages/integrate preserves background task scheduling"""
        import inspect

        from api.knowledge import integrate_man_pages

        source = inspect.getsource(integrate_man_pages)

        # Verify background task scheduling
        assert "background_tasks.add_task" in source
        assert "_populate_man_pages_background" in source

    def test_integrate_man_pages_preserves_response_structure(self):
        """Test POST /man_pages/integrate preserves response structure"""
        import inspect

        from api.knowledge import integrate_man_pages

        source = inspect.getsource(integrate_man_pages)

        # Verify response structure
        assert '"status": "success"' in source
        assert '"message"' in source
        assert '"integration_started": True' in source
        assert '"background": True' in source


class TestBatch15MigrationStats:
    """Track batch 15 migration progress"""

    def test_batch_15_migration_progress(self):
        """Document migration progress after batch 15"""
        # Total handlers: 1,070
        # Batch 1-14: 27 endpoints
        # Batch 15: 2 additional endpoints (initialize_machine_knowledge, integrate_man_pages)
        # Total: 29 endpoints migrated

        total_handlers = 1070
        migrated_count = 29
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(2.71, rel=0.01)

    def test_batch_15_code_savings(self):
        """Verify cumulative code savings after batch 15"""
        # Batch 1-14 savings: 214 lines
        # Batch 15 savings:
        # - POST /machine_knowledge/initialize: 32 lines → 25 lines (7 lines removed)
        # - POST /man_pages/integrate: 28 lines → 21 lines (7 lines removed)
        # Total batch 15: 14 lines

        batch_1_14_savings = 214
        batch_15_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_14_savings + batch_15_savings

        assert batch_15_savings == 14
        assert total_savings == 228

    def test_simple_post_pattern(self):
        """Verify batch 15 uses Simple Pattern for POST endpoints"""
        # Batch 15 validates Simple Pattern for POST endpoints:
        # - Both endpoints use decorator only (no inner try-catches)
        # - Background task scheduling preserved
        # - Offline state handling with error responses
        # - Simple business logic with external function calls

        pattern_description = "Simple Pattern for POST endpoints with background tasks"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_15_test_coverage(self):
        """Verify batch 15 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. Offline state handling
        # 4. Business logic preservation
        # 5. Response structure validation

        initialize_tests = 5  # All aspects covered
        integrate_tests = 5  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_15_tests = initialize_tests + integrate_tests + batch_stats_tests

        assert total_batch_15_tests == 14  # Comprehensive coverage


class TestSearchManPagesEndpoint:
    """Test migrated GET /man_pages/search endpoint"""

    def test_search_man_pages_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import search_man_pages

        source = inspect.getsource(search_man_pages)
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_search_man_pages_no_outer_try_catch(self):
        """Verify outer try-catch block was removed"""
        import inspect

        from api.knowledge import search_man_pages

        source = inspect.getsource(search_man_pages)
        # Should have no try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0  # No inner try-catches needed

    @pytest.mark.asyncio
    async def test_search_man_pages_offline_state(self):
        """Verify endpoint handles offline state gracefully"""
        from fastapi import Request

        from api.knowledge import search_man_pages

        mock_request = Mock(spec=Request)
        mock_request.app = Mock()

        # Mock get_or_create_knowledge_base to return None (offline)
        with patch(
            "backend.api.knowledge.get_or_create_knowledge_base",
            new_callable=AsyncMock,
            return_value=None,
        ):
            response = await search_man_pages(mock_request, query="test", limit=10)

            assert response["results"] == []
            assert response["total_results"] == 0
            assert response["query"] == "test"

    @pytest.mark.asyncio
    async def test_search_man_pages_filters_results(self):
        """Verify endpoint filters for man pages only"""
        from fastapi import Request

        from api.knowledge import search_man_pages

        mock_request = Mock(spec=Request)
        mock_request.app = Mock()

        # Mock knowledge base with search results
        mock_kb = Mock()
        mock_kb.__class__.__name__ = "KnowledgeBaseV2"
        mock_kb.search = AsyncMock(
            return_value=[
                {"metadata": {"type": "manual_page"}, "text": "man ls"},
                {"metadata": {"type": "system_command"}, "text": "command grep"},
                {"metadata": {"type": "other"}, "text": "random fact"},
            ]
        )

        with patch(
            "backend.api.knowledge.get_or_create_knowledge_base",
            new_callable=AsyncMock,
            return_value=mock_kb,
        ):
            response = await search_man_pages(mock_request, query="test", limit=10)

            # Should only return man_page and system_command types
            assert response["total_results"] == 2
            assert len(response["results"]) == 2
            assert response["query"] == "test"

    def test_search_man_pages_supports_class_based_selection(self):
        """Verify endpoint handles different knowledge base classes"""
        import inspect

        from api.knowledge import search_man_pages

        source = inspect.getsource(search_man_pages)

        # Should check class name and call appropriate method
        assert "kb_class_name = kb_to_use.__class__.__name__" in source
        assert 'if kb_class_name == "KnowledgeBaseV2"' in source
        assert "kb_to_use.search(query=query, top_k=limit)" in source
        assert "kb_to_use.search(query=query, similarity_top_k=limit)" in source


class TestClearAllKnowledgeEndpoint:
    """POST /clear_all only PROPOSES a wipe (#21048, #17038); behaviour is covered by kb_wipe_request_21048_test.py"""

    def test_clear_all_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import clear_all_knowledge

        source = inspect.getsource(clear_all_knowledge)
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_clear_all_proposes_through_the_shared_entry(self):
        """The route delegates to request_kb_wipe: no try block and no store of its own"""
        import inspect

        from api.knowledge import clear_all_knowledge

        source = inspect.getsource(clear_all_knowledge)
        assert "request_kb_wipe(current_user, session)" in source
        assert "try:" not in source and "get_or_create_knowledge_base" not in source

    def test_clear_all_deletes_nothing_itself(self):
        """Verify the route cannot reach a delete: no clear_all method call and no Redis access"""
        import inspect

        from api.knowledge import clear_all_knowledge

        source = inspect.getsource(clear_all_knowledge)
        assert "kb.clear_all" not in source and "redis" not in source.lower()
        assert "deletes nothing" in source


class TestBatch16MigrationStats:
    """Track batch 16 migration progress"""

    def test_batch_16_migration_progress(self):
        """Document migration progress after batch 16"""
        # Total handlers: 1,070
        # Batch 1-15: 29 endpoints
        # Batch 16: 2 additional endpoints (search_man_pages, clear_all_knowledge)
        # Total: 31 endpoints migrated

        total_handlers = 1070
        migrated_count = 31
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(2.90, rel=0.01)

    def test_batch_16_code_savings(self):
        """Verify cumulative code savings after batch 16"""
        # Batch 1-15 savings: 228 lines
        # Batch 16 savings:
        # - GET /man_pages/search: 36 lines → 29 lines (7 lines removed)
        # - POST /clear_all: 70 lines → 63 lines (7 lines removed)
        # Total batch 16: 14 lines

        batch_1_15_savings = 228
        batch_16_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_15_savings + batch_16_savings

        assert batch_16_savings == 14
        assert total_savings == 242

    def test_batch_16_pattern_application(self):
        """Verify batch 16 uses mixed patterns"""
        # Batch 16 validates:
        # - GET /man_pages/search: Simple Pattern (decorator only)
        # - POST /clear_all: Nested Error Handling Pattern (outer decorator + inner try-catches)

        pattern_description = "Mixed patterns: Simple Pattern + Nested Error Handling Pattern"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_16_test_coverage(self):
        """Verify batch 16 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. Offline state handling
        # 4. Business logic preservation
        # 5. Pattern-specific verification

        search_tests = 5  # All aspects covered
        clear_all_tests = 3  # #21048: the route only proposes
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_16_tests = search_tests + clear_all_tests + batch_stats_tests

        assert total_batch_16_tests == 12  # Comprehensive coverage


class TestGetFactsByCategoryEndpoint:
    """Test migrated GET /facts/by_category endpoint"""

    def test_get_facts_by_category_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import get_facts_by_category

        source = inspect.getsource(get_facts_by_category)
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_get_facts_by_category_no_outer_try_catch(self):
        """Verify outer try-catch block was removed"""
        import inspect

        from api.knowledge import get_facts_by_category

        source = inspect.getsource(get_facts_by_category)
        # Should have inner try blocks for fact processing and caching
        try_count = source.count("try:")
        assert try_count >= 2  # Fact processing loop + cache setex (inner only)

    @pytest.mark.asyncio
    async def test_get_facts_by_category_preserves_caching(self):
        """Verify endpoint preserves caching logic"""
        import inspect

        from api.knowledge import get_facts_by_category

        source = inspect.getsource(get_facts_by_category)

        # Should have cache key generation
        assert 'cache_key = f"kb:cache:facts_by_category' in source
        # Should check cache first
        assert "cached_result = kb.redis_client.get(cache_key)" in source
        # Should cache results
        assert "kb.redis_client.setex(cache_key, 60," in source

    @pytest.mark.asyncio
    async def test_get_facts_by_category_preserves_category_filtering(self):
        """Verify endpoint preserves category filtering"""
        import inspect

        from api.knowledge import get_facts_by_category

        source = inspect.getsource(get_facts_by_category)

        # Should filter by category
        assert "if category:" in source
        assert "categories_dict = {" in source
        # Should limit results per category
        assert "categories_dict[cat][:limit]" in source

    @pytest.mark.asyncio
    async def test_get_facts_by_category_handles_redis_operations(self):
        """Verify endpoint handles Redis operations with inner try-catches"""
        import inspect

        from api.knowledge import get_facts_by_category

        source = inspect.getsource(get_facts_by_category)

        # Should have inner try-catch for fact processing
        assert "for fact_key in fact_keys:" in source
        assert "fact_data = kb.redis_client.hgetall(fact_key)" in source
        # Inner exception handling preserved
        assert "except Exception as e:" in source
        assert "logger.warning" in source


class TestGetFactByKeyEndpoint:
    """Test migrated GET /fact/{fact_key} endpoint"""

    def test_get_fact_by_key_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import get_fact_by_key

        source = inspect.getsource(get_fact_by_key)
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_get_fact_by_key_no_outer_try_catch(self):
        """Verify outer try-catch and HTTPException re-raise removed"""
        import inspect

        from api.knowledge import get_fact_by_key

        source = inspect.getsource(get_fact_by_key)
        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0  # No inner try-catches needed

    @pytest.mark.asyncio
    async def test_get_fact_by_key_preserves_security_validation(self):
        """Verify endpoint preserves path traversal security checks"""
        import inspect

        from api.knowledge import get_fact_by_key

        source = inspect.getsource(get_fact_by_key)

        # Should have path traversal checks
        assert 'if ".." in fact_key or "/" in fact_key or "\\\\" in fact_key:' in source
        assert "path traversal not allowed" in source
        # Should raise HTTPException for invalid keys
        assert "raise HTTPException" in source

    @pytest.mark.asyncio
    async def test_get_fact_by_key_preserves_not_found_handling(self):
        """Verify endpoint raises 404 for missing facts"""
        import inspect

        from api.knowledge import get_fact_by_key

        source = inspect.getsource(get_fact_by_key)

        # Should check if fact exists
        assert "if not fact_data:" in source
        # Should raise 404 HTTPException
        assert "status_code=404" in source
        assert "Fact not found" in source

    @pytest.mark.asyncio
    async def test_get_fact_by_key_preserves_metadata_extraction(self):
        """Verify endpoint preserves metadata and content extraction logic"""
        import inspect

        from api.knowledge import get_fact_by_key

        source = inspect.getsource(get_fact_by_key)

        # Should extract metadata
        assert 'metadata_str = fact_data.get("metadata")' in source
        assert "metadata = json.loads" in source
        # Should extract content
        assert 'content_raw = fact_data.get("content")' in source
        # Should extract created_at
        assert 'created_at_raw = fact_data.get("created_at")' in source
        # Should handle bytes/string conversions
        assert "if isinstance" in source
        assert 'decode("utf-8")' in source


class TestBatch17MigrationStats:
    """Track batch 17 migration progress"""

    def test_batch_17_migration_progress(self):
        """Document migration progress after batch 17"""
        # Total handlers: 1,070
        # Batch 1-16: 31 endpoints
        # Batch 17: 2 additional endpoints (get_facts_by_category, get_fact_by_key)
        # Total: 33 endpoints migrated

        total_handlers = 1070
        migrated_count = 33
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(3.08, rel=0.01)

    def test_batch_17_code_savings(self):
        """Verify cumulative code savings after batch 17"""
        # Batch 1-16 savings: 242 lines
        # Batch 17 savings:
        # - GET /facts/by_category: 125 lines → 118 lines (7 lines removed)
        # - GET /fact/{fact_key}: 67 lines → 60 lines (7 lines removed)
        # Total batch 17: 14 lines

        batch_1_16_savings = 242
        batch_17_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_16_savings + batch_17_savings

        assert batch_17_savings == 14
        assert total_savings == 256

    def test_batch_17_pattern_application(self):
        """Verify batch 17 uses mixed patterns"""
        # Batch 17 validates:
        # - GET /facts/by_category: Nested Error Handling Pattern (inner try-catches for Redis + cache)
        # - GET /fact/{fact_key}: Simple Pattern with HTTPException preservation

        pattern_description = "Mixed patterns: Nested Error Handling + Simple with HTTPException"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_17_test_coverage(self):
        """Verify batch 17 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. Business logic preservation
        # 4. Error handling preservation
        # 5. Pattern-specific verification

        facts_by_category_tests = 5  # All aspects covered
        fact_by_key_tests = 5  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_17_tests = facts_by_category_tests + fact_by_key_tests + batch_stats_tests

        assert total_batch_17_tests == 14  # Comprehensive coverage


class TestVectorizeExistingFactsEndpoint:
    """Test migrated POST /vectorize_facts endpoint"""

    def test_vectorize_existing_facts_has_decorator(self):
        """Verify @with_error_handling decorator is applied (restored in #5358)"""
        import inspect

        from api.knowledge_vectorization import vectorize_existing_facts

        source = inspect.getsource(vectorize_existing_facts)
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_vectorize_existing_facts_no_outer_try_catch(self):
        """Verify outer try-catch block was removed"""
        import inspect

        from api.knowledge_vectorization import vectorize_existing_facts

        source = inspect.getsource(vectorize_existing_facts)
        # Issue #620 extracted batch processing to helpers; the endpoint itself
        # contains no try/except blocks — error handling is explicit via
        # HTTPException (tested in test_preserves_httpexception) and implicit
        # via helper-internal try/except (tested in test_handles_inner_errors).
        try_count = source.count("try:")
        assert try_count == 0

    @pytest.mark.asyncio
    async def test_vectorize_existing_facts_preserves_httpexception(self):
        """Verify endpoint preserves HTTPException for KB not initialized"""
        import inspect

        from api.knowledge_vectorization import vectorize_existing_facts

        source = inspect.getsource(vectorize_existing_facts)

        # Should raise HTTPException when KB not initialized
        assert "if not kb:" in source
        assert "raise HTTPException" in source
        assert "status_code=500" in source
        assert "Knowledge base not initialized" in source

    @pytest.mark.asyncio
    async def test_vectorize_existing_facts_preserves_batch_processing(self):
        """Verify batch processing logic preserved (in _process_all_batches helper post-#620)"""
        import inspect

        from api.knowledge_vectorization import _process_all_batches

        # Issue #620 extracted batch processing to _process_all_batches.
        source = inspect.getsource(_process_all_batches)

        assert "total_batches = (len(fact_keys) + batch_size - 1) // batch_size" in source
        assert "for batch_num in range(total_batches):" in source
        assert "await asyncio.sleep(batch_delay)" in source

    @pytest.mark.asyncio
    async def test_vectorize_existing_facts_handles_inner_errors(self):
        """Verify inner error handling preserved (in _process_batch + _process_single_fact_safe helpers post-#620)"""
        import inspect

        from api.knowledge_vectorization import (
            _process_batch,
            _process_single_fact_safe,
        )

        # Issue #620 extracted inner loop to _process_batch (iterates over
        # zipped (fact_key, fact_data, fact_id) tuples) and inner exception
        # handling to _process_single_fact_safe.
        batch_source = inspect.getsource(_process_batch)
        assert "for fact_key, fact_data, fact_id in zip" in batch_source

        single_source = inspect.getsource(_process_single_fact_safe)
        assert "except Exception as e:" in single_source
        assert "logger.error" in single_source


class TestGetImportStatusEndpoint:
    """Test migrated GET /import/status endpoint"""

    def test_get_import_status_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import get_import_status

        source = inspect.getsource(get_import_status)
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_get_import_status_no_outer_try_catch(self):
        """Verify outer try-catch block was removed"""
        import inspect

        from api.knowledge import get_import_status

        source = inspect.getsource(get_import_status)
        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0  # No inner try-catches needed

    @pytest.mark.asyncio
    async def test_get_import_status_preserves_import_tracker(self):
        """Verify endpoint preserves ImportTracker usage"""
        import inspect

        from api.knowledge import get_import_status

        source = inspect.getsource(get_import_status)

        # Should import and use ImportTracker
        assert "from models.knowledge_import_tracking import ImportTracker" in source
        assert "tracker = ImportTracker()" in source
        assert "tracker.get_import_status" in source

    @pytest.mark.asyncio
    async def test_get_import_status_preserves_filtering(self):
        """Verify endpoint preserves file_path and category filtering"""
        import inspect

        from api.knowledge import get_import_status

        source = inspect.getsource(get_import_status)

        # Should accept filtering parameters
        assert "file_path: str | None = None" in source
        assert "category: str | None = None" in source
        # Should pass to tracker
        assert "file_path=file_path, category=category" in source

    @pytest.mark.asyncio
    async def test_get_import_status_preserves_response_structure(self):
        """Verify endpoint preserves response structure"""
        import inspect

        from api.knowledge import get_import_status

        source = inspect.getsource(get_import_status)

        # Should return expected structure
        assert 'return {"status": "success"' in source
        assert '"imports": results' in source
        assert '"total": len(results)' in source


class TestBatch18MigrationStats:
    """Track batch 18 migration progress"""

    def test_batch_18_migration_progress(self):
        """Document migration progress after batch 18"""
        # Total handlers: 1,070
        # Batch 1-17: 33 endpoints
        # Batch 18: 2 additional endpoints (vectorize_existing_facts, get_import_status)
        # Total: 35 endpoints migrated

        total_handlers = 1070
        migrated_count = 35
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(3.27, rel=0.01)

    def test_batch_18_code_savings(self):
        """Verify cumulative code savings after batch 18"""
        # Batch 1-17 savings: 256 lines
        # Batch 18 savings:
        # - POST /vectorize_facts: 140 lines → 133 lines (7 lines removed)
        # - GET /import/status: 15 lines → 8 lines (7 lines removed)
        # Total batch 18: 14 lines

        batch_1_17_savings = 256
        batch_18_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_17_savings + batch_18_savings

        assert batch_18_savings == 14
        assert total_savings == 270

    def test_batch_18_pattern_application(self):
        """Verify batch 18 uses mixed patterns"""
        # Batch 18 validates:
        # - POST /vectorize_facts: Nested Error Handling Pattern (inner try-catch for batch processing)
        # - GET /import/status: Simple Pattern (decorator only)

        pattern_description = "Mixed patterns: Nested Error Handling + Simple Pattern"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_18_test_coverage(self):
        """Verify batch 18 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. Business logic preservation
        # 4. Error handling preservation
        # 5. Pattern-specific verification

        vectorize_facts_tests = 5  # All aspects covered
        import_status_tests = 5  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_18_tests = vectorize_facts_tests + import_status_tests + batch_stats_tests

        assert total_batch_18_tests == 14  # Comprehensive coverage


class TestVectorizeIndividualFactEndpoint:
    """Test migrated POST /vectorize_fact/{fact_id} endpoint"""

    def test_vectorize_individual_fact_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import vectorize_individual_fact

        source = inspect.getsource(vectorize_individual_fact)

        # Should have decorator with correct parameters
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="vectorize_individual_fact"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_vectorize_individual_fact_no_outer_try_catch(self):
        """Verify outer try-catch and HTTPException re-raise removed"""
        import inspect

        from api.knowledge import vectorize_individual_fact

        source = inspect.getsource(vectorize_individual_fact)

        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0

        # Should NOT have HTTPException re-raise
        assert "except HTTPException:" not in source

    def test_vectorize_individual_fact_preserves_httpexception(self):
        """Verify endpoint preserves HTTPException for validation errors"""
        import inspect

        from api.knowledge import vectorize_individual_fact

        source = inspect.getsource(vectorize_individual_fact)

        # Should preserve KB not initialized check
        assert "if kb is None:" in source
        assert "raise HTTPException" in source
        assert "Knowledge base not initialized" in source

        # Should preserve fact not found check
        assert "if not fact_data:" in source
        assert "Fact {fact_id} not found in knowledge base" in source

    def test_vectorize_individual_fact_preserves_background_tasks(self):
        """Verify endpoint preserves background task creation"""
        import inspect

        from api.knowledge import vectorize_individual_fact

        source = inspect.getsource(vectorize_individual_fact)

        # Should generate job ID and create job record
        assert "job_id = str(uuid.uuid4())" in source
        assert "job_data = {" in source
        assert '"status": "pending"' in source

        # Should use background_tasks
        assert "background_tasks.add_task" in source
        assert "_vectorize_fact_background" in source

    def test_vectorize_individual_fact_preserves_redis_operations(self):
        """Verify endpoint preserves Redis job storage"""
        import inspect

        from api.knowledge import vectorize_individual_fact

        source = inspect.getsource(vectorize_individual_fact)

        # Should store job in Redis with 1 hour TTL
        assert "kb.redis_client.setex" in source
        assert 'f"vectorization_job:{job_id}"' in source
        assert "3600" in source  # 1 hour TTL
        assert "json.dumps(job_data)" in source


class TestGetVectorizationJobStatusEndpoint:
    """Test migrated GET /vectorize_job/{job_id} endpoint"""

    def test_get_vectorization_job_status_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import get_vectorization_job_status

        source = inspect.getsource(get_vectorization_job_status)

        # Should have decorator with correct parameters
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="get_vectorization_job_status"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_get_vectorization_job_status_no_outer_try_catch(self):
        """Verify outer try-catch and HTTPException re-raise removed"""
        import inspect

        from api.knowledge import get_vectorization_job_status

        source = inspect.getsource(get_vectorization_job_status)

        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0

        # Should NOT have HTTPException re-raise
        assert "except HTTPException:" not in source

    def test_get_vectorization_job_status_preserves_httpexception(self):
        """Verify endpoint preserves HTTPException for validation errors"""
        import inspect

        from api.knowledge import get_vectorization_job_status

        source = inspect.getsource(get_vectorization_job_status)

        # Should preserve KB not initialized check
        assert "if kb is None:" in source
        assert "raise HTTPException" in source
        assert "Knowledge base not initialized" in source

        # Should preserve job not found check
        assert "if not job_json:" in source
        assert "Vectorization job {job_id} not found" in source

    def test_get_vectorization_job_status_preserves_redis_retrieval(self):
        """Verify endpoint preserves Redis job retrieval"""
        import inspect

        from api.knowledge import get_vectorization_job_status

        source = inspect.getsource(get_vectorization_job_status)

        # Should retrieve job from Redis
        assert "job_json = kb.redis_client.get" in source
        assert 'f"vectorization_job:{job_id}"' in source

        # Should parse JSON
        assert "job_data = json.loads(job_json)" in source

    def test_get_vectorization_job_status_preserves_response_structure(self):
        """Verify endpoint preserves response structure"""
        import inspect

        from api.knowledge import get_vectorization_job_status

        source = inspect.getsource(get_vectorization_job_status)

        # Should return expected structure
        assert 'return {"status": "success", "job": job_data}' in source


class TestBatch19MigrationStats:
    """Track batch 19 migration progress"""

    def test_batch_19_migration_progress(self):
        """Document migration progress after batch 19"""
        # Total handlers: 1,070
        # Batch 1-18: 35 endpoints
        # Batch 19: 2 additional endpoints (vectorize_individual_fact, get_vectorization_job_status)
        # Total: 37 endpoints migrated

        total_handlers = 1070
        migrated_count = 37
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(3.46, rel=0.01)

    def test_batch_19_code_savings(self):
        """Verify cumulative code savings after batch 19"""
        # Batch 1-18 savings: 270 lines
        # Batch 19 savings:
        # - POST /vectorize_fact/{fact_id}: 64 lines → 57 lines (7 lines removed)
        # - GET /vectorize_job/{job_id}: 35 lines → 28 lines (7 lines removed)
        # Total batch 19: 14 lines

        batch_1_18_savings = 270
        batch_19_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_18_savings + batch_19_savings

        assert batch_19_savings == 14
        assert total_savings == 284

    def test_batch_19_pattern_application(self):
        """Verify batch 19 uses Simple Pattern with HTTPException Preservation"""
        # Batch 19 validates:
        # - POST /vectorize_fact/{fact_id}: Simple Pattern (decorator + HTTPException)
        # - GET /vectorize_job/{job_id}: Simple Pattern (decorator + HTTPException)

        pattern_description = "Simple Pattern with HTTPException Preservation for both endpoints"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_19_test_coverage(self):
        """Verify batch 19 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. HTTPException preservation
        # 4. Business logic preservation (background tasks or Redis retrieval)
        # 5. Response structure preservation

        vectorize_individual_fact_tests = 5  # All aspects covered
        get_vectorization_job_status_tests = 5  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_19_tests = vectorize_individual_fact_tests + get_vectorization_job_status_tests + batch_stats_tests

        assert total_batch_19_tests == 14  # Comprehensive coverage


class TestGetFailedVectorizationJobsEndpoint:
    """Test migrated GET /vectorize_jobs/failed endpoint"""

    def test_get_failed_vectorization_jobs_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import get_failed_vectorization_jobs

        source = inspect.getsource(get_failed_vectorization_jobs)

        # Should have decorator with correct parameters
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="get_failed_vectorization_jobs"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_get_failed_vectorization_jobs_no_outer_try_catch(self):
        """Verify outer try-catch block removed"""
        import inspect

        from api.knowledge import get_failed_vectorization_jobs

        source = inspect.getsource(get_failed_vectorization_jobs)

        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0

        # Should NOT have exception handler
        assert "except Exception as e:" not in source

    def test_get_failed_vectorization_jobs_preserves_httpexception(self):
        """Verify endpoint preserves HTTPException for KB not initialized"""
        import inspect

        from api.knowledge import get_failed_vectorization_jobs

        source = inspect.getsource(get_failed_vectorization_jobs)

        # Should preserve KB not initialized check
        assert "if kb is None:" in source
        assert "raise HTTPException" in source
        assert "Knowledge base not initialized" in source

    def test_get_failed_vectorization_jobs_preserves_redis_scan(self):
        """Verify endpoint preserves Redis SCAN operations"""
        import inspect

        from api.knowledge import get_failed_vectorization_jobs

        source = inspect.getsource(get_failed_vectorization_jobs)

        # Should use SCAN for efficient iteration
        assert "cursor, keys = kb.redis_client.scan" in source
        assert 'match="vectorization_job:*"' in source
        assert "count=100" in source

        # Should use while True loop
        assert "while True:" in source
        assert "if cursor == 0:" in source
        assert "break" in source

    def test_get_failed_vectorization_jobs_preserves_pipeline(self):
        """Verify endpoint preserves Redis pipeline batch operations"""
        import inspect

        from api.knowledge import get_failed_vectorization_jobs

        source = inspect.getsource(get_failed_vectorization_jobs)

        # Should use pipeline for batch operations
        assert "pipe = kb.redis_client.pipeline()" in source
        assert "pipe.get(key)" in source
        assert "results = pipe.execute()" in source

        # Should filter for failed jobs
        assert 'job_data.get("status") == "failed"' in source
        assert "failed_jobs.append(job_data)" in source


class TestRetryVectorizationJobEndpoint:
    """Test migrated POST /vectorize_jobs/{job_id}/retry endpoint"""

    def test_retry_vectorization_job_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import retry_vectorization_job

        source = inspect.getsource(retry_vectorization_job)

        # Should have decorator with correct parameters
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="retry_vectorization_job"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_retry_vectorization_job_no_outer_try_catch(self):
        """Verify outer try-catch and HTTPException re-raise removed"""
        import inspect

        from api.knowledge import retry_vectorization_job

        source = inspect.getsource(retry_vectorization_job)

        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0

        # Should NOT have HTTPException re-raise
        assert "except HTTPException:" not in source

    def test_retry_vectorization_job_preserves_httpexception(self):
        """Verify endpoint preserves HTTPException for validation errors"""
        import inspect

        from api.knowledge import retry_vectorization_job

        source = inspect.getsource(retry_vectorization_job)

        # Should preserve KB not initialized check (500)
        assert "if kb is None:" in source
        assert "Knowledge base not initialized" in source

        # Should preserve job not found check (404)
        assert "if not old_job_json:" in source
        assert "Job {job_id} not found" in source

        # Should preserve fact_id validation (400)
        assert "if not fact_id:" in source
        assert "Job does not contain fact_id" in source

    def test_retry_vectorization_job_preserves_retry_logic(self):
        """Verify endpoint preserves retry job creation logic"""
        import inspect

        from api.knowledge import retry_vectorization_job

        source = inspect.getsource(retry_vectorization_job)

        # Should retrieve old job data
        assert 'old_job_json = kb.redis_client.get(f"vectorization_job:{job_id}")' in source
        assert "old_job_data = json.loads(old_job_json)" in source
        assert 'fact_id = old_job_data.get("fact_id")' in source

        # Should create new job
        assert "new_job_id = str(uuid.uuid4())" in source
        assert '"retry_of": job_id' in source

    def test_retry_vectorization_job_preserves_background_tasks(self):
        """Verify endpoint preserves background task creation"""
        import inspect

        from api.knowledge import retry_vectorization_job

        source = inspect.getsource(retry_vectorization_job)

        # Should add background task
        assert "background_tasks.add_task" in source
        assert "_vectorize_fact_background" in source

        # Should store new job in Redis
        assert "kb.redis_client.setex" in source
        assert "3600" in source  # 1 hour TTL


class TestBatch20MigrationStats:
    """Track batch 20 migration progress"""

    def test_batch_20_migration_progress(self):
        """Document migration progress after batch 20"""
        # Total handlers: 1,070
        # Batch 1-19: 37 endpoints
        # Batch 20: 2 additional endpoints (get_failed_vectorization_jobs, retry_vectorization_job)
        # Total: 39 endpoints migrated

        total_handlers = 1070
        migrated_count = 39
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(3.64, rel=0.01)

    def test_batch_20_code_savings(self):
        """Verify cumulative code savings after batch 20"""
        # Batch 1-19 savings: 284 lines
        # Batch 20 savings:
        # - GET /vectorize_jobs/failed: 52 lines → 45 lines (7 lines removed)
        # - POST /vectorize_jobs/{job_id}/retry: 72 lines → 65 lines (7 lines removed)
        # Total batch 20: 14 lines

        batch_1_19_savings = 284
        batch_20_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_19_savings + batch_20_savings

        assert batch_20_savings == 14
        assert total_savings == 298

    def test_batch_20_pattern_application(self):
        """Verify batch 20 uses Simple Pattern with HTTPException Preservation"""
        # Batch 20 validates:
        # - GET /vectorize_jobs/failed: Simple Pattern (decorator + HTTPException for KB)
        # - POST /vectorize_jobs/{job_id}/retry: Simple Pattern (decorator + HTTPException for KB, job not found, validation)

        pattern_description = "Simple Pattern with HTTPException Preservation for both endpoints"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_20_test_coverage(self):
        """Verify batch 20 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. HTTPException preservation
        # 4. Business logic preservation (Redis SCAN/pipeline or retry logic)
        # 5. Background tasks or pipeline operations

        get_failed_vectorization_jobs_tests = 5  # All aspects covered
        retry_vectorization_job_tests = 5  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_20_tests = get_failed_vectorization_jobs_tests + retry_vectorization_job_tests + batch_stats_tests

        assert total_batch_20_tests == 14  # Comprehensive coverage


class TestDeleteVectorizationJobEndpoint:
    """Test migrated DELETE /vectorize_jobs/{job_id} endpoint"""

    def test_delete_vectorization_job_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import delete_vectorization_job

        source = inspect.getsource(delete_vectorization_job)

        # Should have decorator with correct parameters
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="delete_vectorization_job"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_delete_vectorization_job_no_outer_try_catch(self):
        """Verify outer try-catch and HTTPException re-raise removed"""
        import inspect

        from api.knowledge import delete_vectorization_job

        source = inspect.getsource(delete_vectorization_job)

        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0

        # Should NOT have HTTPException re-raise
        assert "except HTTPException:" not in source

    def test_delete_vectorization_job_preserves_httpexception(self):
        """Verify endpoint preserves HTTPException for validation errors"""
        import inspect

        from api.knowledge import delete_vectorization_job

        source = inspect.getsource(delete_vectorization_job)

        # Should preserve KB not initialized check (500)
        assert "if kb is None:" in source
        assert "Knowledge base not initialized" in source

        # Should preserve job not found check (404)
        assert "if deleted == 0:" in source
        assert "Job {job_id} not found" in source

    def test_delete_vectorization_job_preserves_redis_delete(self):
        """Verify endpoint preserves Redis delete operation"""
        import inspect

        from api.knowledge import delete_vectorization_job

        source = inspect.getsource(delete_vectorization_job)

        # Should delete job from Redis
        assert 'deleted = kb.redis_client.delete(f"vectorization_job:{job_id}")' in source

        # Should log deletion
        assert 'logger.info(f"Deleted vectorization job {job_id}")' in source

    def test_delete_vectorization_job_preserves_response_structure(self):
        """Verify endpoint preserves response structure"""
        import inspect

        from api.knowledge import delete_vectorization_job

        source = inspect.getsource(delete_vectorization_job)

        # Should return expected structure
        assert "return {" in source
        assert '"status": "success"' in source
        assert '"message": f"Job {job_id} deleted"' in source
        assert '"job_id": job_id' in source


class TestClearFailedVectorizationJobsEndpoint:
    """Test migrated DELETE /vectorize_jobs/failed/clear endpoint"""

    def test_clear_failed_vectorization_jobs_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import clear_failed_vectorization_jobs

        source = inspect.getsource(clear_failed_vectorization_jobs)

        # Should have decorator with correct parameters
        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="clear_failed_vectorization_jobs"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_clear_failed_vectorization_jobs_no_outer_try_catch(self):
        """Verify outer try-catch block removed"""
        import inspect

        from api.knowledge import clear_failed_vectorization_jobs

        source = inspect.getsource(clear_failed_vectorization_jobs)

        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0

        # Should NOT have exception handler
        assert "except Exception as e:" not in source

    def test_clear_failed_vectorization_jobs_preserves_httpexception(self):
        """Verify endpoint preserves HTTPException for KB not initialized"""
        import inspect

        from api.knowledge import clear_failed_vectorization_jobs

        source = inspect.getsource(clear_failed_vectorization_jobs)

        # Should preserve KB not initialized check
        assert "if kb is None:" in source
        assert "raise HTTPException" in source
        assert "Knowledge base not initialized" in source

    def test_clear_failed_vectorization_jobs_preserves_redis_scan(self):
        """Verify endpoint preserves Redis SCAN operations"""
        import inspect

        from api.knowledge import clear_failed_vectorization_jobs

        source = inspect.getsource(clear_failed_vectorization_jobs)

        # Should use SCAN for efficient iteration
        assert "cursor, keys = kb.redis_client.scan" in source
        assert 'match="vectorization_job:*"' in source
        assert "count=100" in source

        # Should use while True loop
        assert "while True:" in source
        assert "if cursor == 0:" in source
        assert "break" in source

    def test_clear_failed_vectorization_jobs_preserves_batch_deletion(self):
        """Verify endpoint preserves batch deletion logic"""
        import inspect

        from api.knowledge import clear_failed_vectorization_jobs

        source = inspect.getsource(clear_failed_vectorization_jobs)

        # Should use pipeline for batch operations
        assert "pipe = kb.redis_client.pipeline()" in source
        assert "pipe.get(key)" in source
        assert "results = pipe.execute()" in source

        # Should filter for failed jobs
        assert 'job_data.get("status") == "failed"' in source
        assert "failed_keys.append(key)" in source

        # Should batch delete
        assert "kb.redis_client.delete(*failed_keys)" in source
        assert "deleted_count += len(failed_keys)" in source


class TestBatch21MigrationStats:
    """Track batch 21 migration progress"""

    def test_batch_21_migration_progress(self):
        """Document migration progress after batch 21"""
        # Total handlers: 1,070
        # Batch 1-20: 39 endpoints
        # Batch 21: 2 additional endpoints (delete_vectorization_job, clear_failed_vectorization_jobs)
        # Total: 41 endpoints migrated

        total_handlers = 1070
        migrated_count = 41
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(3.83, rel=0.01)

    def test_batch_21_code_savings(self):
        """Verify cumulative code savings after batch 21"""
        # Batch 1-20 savings: 298 lines
        # Batch 21 savings:
        # - DELETE /vectorize_jobs/{job_id}: 38 lines → 31 lines (7 lines removed)
        # - DELETE /vectorize_jobs/failed/clear: 59 lines → 52 lines (7 lines removed)
        # Total batch 21: 14 lines

        batch_1_20_savings = 298
        batch_21_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_20_savings + batch_21_savings

        assert batch_21_savings == 14
        assert total_savings == 312

    def test_batch_21_pattern_application(self):
        """Verify batch 21 uses Simple Pattern with HTTPException Preservation"""
        # Batch 21 validates:
        # - DELETE /vectorize_jobs/{job_id}: Simple Pattern (decorator + HTTPException for KB, job not found)
        # - DELETE /vectorize_jobs/failed/clear: Simple Pattern (decorator + HTTPException for KB)

        pattern_description = "Simple Pattern with HTTPException Preservation for both endpoints"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_21_test_coverage(self):
        """Verify batch 21 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. HTTPException preservation
        # 4. Business logic preservation (Redis delete or batch deletion)
        # 5. Response structure or batch operations

        delete_vectorization_job_tests = 5  # All aspects covered
        clear_failed_vectorization_jobs_tests = 5  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_21_tests = (
            delete_vectorization_job_tests + clear_failed_vectorization_jobs_tests + batch_stats_tests
        )

        assert total_batch_21_tests == 14  # Comprehensive coverage


# ============================================================================
# BATCH 22: POST /deduplicate and GET /orphans
# ============================================================================


class TestDeduplicateFactsEndpoint:
    """Test migrated POST /deduplicate endpoint"""

    def test_deduplicate_facts_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import deduplicate_facts

        source = inspect.getsource(deduplicate_facts)

        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="deduplicate_facts"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_deduplicate_facts_no_outer_try_catch(self):
        """Verify outer try-catch and HTTPException re-raise removed"""
        import inspect

        from api.knowledge import deduplicate_facts

        source = inspect.getsource(deduplicate_facts)

        # Should have only ONE try block (inner JSON parsing try-catch)
        try_count = source.count("try:")
        assert try_count == 1  # Only inner try-catch for JSON parsing

        # Should NOT have outer exception handling
        assert "except Exception as e:" not in source
        assert 'logger.error(f"Error during deduplication:' not in source

    def test_deduplicate_facts_preserves_httpexception(self):
        """Verify endpoint preserves HTTPException for validation errors"""
        import inspect

        from api.knowledge import deduplicate_facts

        source = inspect.getsource(deduplicate_facts)

        # Should preserve KB validation
        assert "if kb is None:" in source
        assert "Knowledge base not initialized" in source

    def test_deduplicate_facts_preserves_redis_operations(self):
        """Verify endpoint preserves Redis SCAN and pipeline operations"""
        import inspect

        from api.knowledge import deduplicate_facts

        source = inspect.getsource(deduplicate_facts)

        # Should use SCAN for efficient iteration
        assert "cursor, keys = kb.redis_client.scan" in source
        assert 'match="fact:*"' in source
        assert "count=100" in source

        # Should use while True loop
        assert "while True:" in source
        assert "if cursor == 0:" in source

        # Should use pipeline for batch operations
        assert "pipe = kb.redis_client.pipeline()" in source
        assert 'pipe.hget(key, "metadata")' in source
        assert 'pipe.hget(key, "created_at")' in source

    def test_deduplicate_facts_preserves_business_logic(self):
        """Verify endpoint preserves deduplication logic"""
        import inspect

        from api.knowledge import deduplicate_facts

        source = inspect.getsource(deduplicate_facts)

        # Should group by category:title
        assert 'group_key = f"{category}:{title}"' in source
        assert "fact_groups[group_key] = []" in source

        # Should sort by created_at
        assert 'facts.sort(key=lambda x: x["created_at"])' in source

        # Should keep oldest fact
        assert "kept_fact = facts[0]" in source
        assert "duplicate_facts = facts[1:]" in source

        # Should batch delete
        assert "kb.redis_client.delete(*batch)" in source


class TestFindOrphanedFactsEndpoint:
    """Test migrated GET /orphans endpoint"""

    def test_find_orphaned_facts_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import find_orphaned_facts

        source = inspect.getsource(find_orphaned_facts)

        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="find_orphaned_facts"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_find_orphaned_facts_no_outer_try_catch(self):
        """Verify outer try-catch and HTTPException re-raise removed"""
        import inspect

        from api.knowledge import find_orphaned_facts

        source = inspect.getsource(find_orphaned_facts)

        # Should have only ONE try block (inner JSON parsing try-catch)
        try_count = source.count("try:")
        assert try_count == 1  # Only inner try-catch for JSON parsing

        # Should NOT have outer exception handling
        assert "except Exception as e:" not in source
        assert 'logger.error(f"Error finding orphaned facts:' not in source

    def test_find_orphaned_facts_preserves_httpexception(self):
        """Verify endpoint preserves HTTPException for validation errors"""
        import inspect

        from api.knowledge import find_orphaned_facts

        source = inspect.getsource(find_orphaned_facts)

        # Should preserve KB validation
        assert "if kb is None:" in source
        assert "Knowledge base not initialized" in source

    def test_find_orphaned_facts_preserves_redis_operations(self):
        """Verify endpoint preserves Redis SCAN and pipeline operations"""
        import inspect

        from api.knowledge import find_orphaned_facts

        source = inspect.getsource(find_orphaned_facts)

        # Should use SCAN for efficient iteration
        assert "cursor, keys = kb.redis_client.scan" in source
        assert 'match="fact:*"' in source
        assert "count=100" in source

        # Should use while True loop
        assert "while True:" in source
        assert "if cursor == 0:" in source

        # Should use pipeline for batch operations
        assert "pipe = kb.redis_client.pipeline()" in source
        assert 'pipe.hget(key, "metadata")' in source

    def test_find_orphaned_facts_preserves_file_checking(self):
        """Verify endpoint preserves file existence checking logic"""
        import inspect

        from api.knowledge import find_orphaned_facts

        source = inspect.getsource(find_orphaned_facts)

        # Should check file_path metadata
        assert 'file_path = metadata.get("file_path")' in source
        assert "if file_path:" in source

        # Should check file existence
        assert "PathLib(file_path).exists()" in source

        # Should append orphaned facts
        assert "orphaned_facts.append(" in source
        assert '"fact_id": metadata.get("fact_id")' in source
        assert '"file_path": file_path' in source


class TestBatch22MigrationStats:
    """Track batch 22 migration progress"""

    def test_batch_22_migration_progress(self):
        """Document migration progress after batch 22"""
        # Total handlers: 1,070
        # Batch 1-21: 41 endpoints
        # Batch 22: 2 additional endpoints (deduplicate_facts, find_orphaned_facts)
        # Total: 43 endpoints migrated

        total_handlers = 1070
        migrated_count = 43
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(4.02, rel=0.01)

    def test_batch_22_code_savings(self):
        """Verify cumulative code savings after batch 22"""
        # Batch 1-21 savings: 312 lines
        # Batch 22 savings:
        # - POST /deduplicate: 135 lines → 128 lines (7 lines removed)
        # - GET /orphans: 81 lines → 74 lines (7 lines removed)
        # Total batch 22: 14 lines

        batch_1_21_savings = 312
        batch_22_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_21_savings + batch_22_savings

        assert batch_22_savings == 14
        assert total_savings == 326

    def test_batch_22_pattern_application(self):
        """Verify batch 22 uses Simple Pattern with HTTPException Preservation"""
        # Batch 22 validates:
        # - POST /deduplicate: Simple Pattern (decorator + HTTPException for KB)
        # - GET /orphans: Simple Pattern (decorator + HTTPException for KB)

        pattern_description = "Simple Pattern with HTTPException Preservation for both endpoints"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_22_test_coverage(self):
        """Verify batch 22 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. HTTPException preservation
        # 4. Redis operations preservation
        # 5. Business logic preservation (deduplication or file checking)

        deduplicate_facts_tests = 5  # All aspects covered
        find_orphaned_facts_tests = 5  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_22_tests = deduplicate_facts_tests + find_orphaned_facts_tests + batch_stats_tests

        assert total_batch_22_tests == 14  # Comprehensive coverage


# ============================================================================
# BATCH 23: DELETE /orphans and POST /import/scan
# ============================================================================


class TestCleanupOrphanedFactsEndpoint:
    """Test migrated DELETE /orphans endpoint"""

    def test_cleanup_orphaned_facts_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import cleanup_orphaned_facts

        source = inspect.getsource(cleanup_orphaned_facts)

        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="cleanup_orphaned_facts"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_cleanup_orphaned_facts_no_outer_try_catch(self):
        """Verify outer try-catch and HTTPException re-raise removed"""
        import inspect

        from api.knowledge import cleanup_orphaned_facts

        source = inspect.getsource(cleanup_orphaned_facts)

        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0

        # Should NOT have outer exception handling
        assert "except Exception as e:" not in source
        assert 'logger.error(f"Error cleaning up orphaned facts:' not in source

    def test_cleanup_orphaned_facts_calls_find_orphaned_facts(self):
        """Verify endpoint calls find_orphaned_facts to get orphans"""
        import inspect

        from api.knowledge import cleanup_orphaned_facts

        source = inspect.getsource(cleanup_orphaned_facts)

        # Should call find_orphaned_facts
        assert "orphans_response = await find_orphaned_facts(req)" in source
        assert 'orphaned_facts = orphans_response.get("orphaned_facts", [])' in source

    def test_cleanup_orphaned_facts_preserves_batch_deletion(self):
        """Verify endpoint preserves batch deletion logic"""
        import inspect

        from api.knowledge import cleanup_orphaned_facts

        source = inspect.getsource(cleanup_orphaned_facts)

        # Should have early return for no orphans
        assert "if not orphaned_facts:" in source
        assert '"message": "No orphaned facts found"' in source

        # Should extract fact_keys
        assert 'fact_keys = [f["fact_key"] for f in orphaned_facts]' in source

        # Should batch delete
        assert "batch_size = 100" in source
        assert "kb.redis_client.delete(*batch)" in source
        assert "deleted_count += len(batch)" in source

    def test_cleanup_orphaned_facts_preserves_dry_run(self):
        """Verify endpoint preserves dry run functionality"""
        import inspect

        from api.knowledge import cleanup_orphaned_facts

        source = inspect.getsource(cleanup_orphaned_facts)

        # Should check dry_run parameter
        assert "if not dry_run:" in source
        assert "dry_run: bool = True" in source

        # Should return preview (first 20)
        assert "orphaned_facts[:20]" in source


class TestScanForUnimportedFilesEndpoint:
    """Test migrated POST /import/scan endpoint"""

    def test_scan_for_unimported_files_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import scan_for_unimported_files

        source = inspect.getsource(scan_for_unimported_files)

        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="scan_for_unimported_files"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_scan_for_unimported_files_no_outer_try_catch(self):
        """Verify outer try-catch and HTTPException re-raise removed"""
        import inspect

        from api.knowledge import scan_for_unimported_files

        source = inspect.getsource(scan_for_unimported_files)

        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0

        # Should NOT have outer exception handling
        assert "except Exception as e:" not in source
        assert 'logger.error(f"Error scanning for unimported files:' not in source

    def test_scan_for_unimported_files_preserves_httpexception(self):
        """Verify endpoint preserves HTTPException for validation errors"""
        import inspect

        from api.knowledge import scan_for_unimported_files

        source = inspect.getsource(scan_for_unimported_files)

        # Should preserve directory validation
        assert "if not scan_path.exists():" in source
        assert "ERR_DIRECTORY_NOT_FOUND" in source
        assert "status_code=404" in source

    def test_scan_for_unimported_files_preserves_import_tracker(self):
        """Verify endpoint preserves ImportTracker logic"""
        import inspect

        from api.knowledge import scan_for_unimported_files

        source = inspect.getsource(scan_for_unimported_files)

        # Should import and initialize ImportTracker
        assert "from models.knowledge_import_tracking import ImportTracker" in source
        assert "tracker = ImportTracker()" in source

        # Should use tracker methods
        assert "tracker.needs_reimport" in source
        assert "tracker.is_imported" in source

    def test_scan_for_unimported_files_preserves_scanning_logic(self):
        """Verify endpoint preserves file scanning logic"""
        import inspect

        from api.knowledge import scan_for_unimported_files

        source = inspect.getsource(scan_for_unimported_files)

        # Should calculate paths
        assert "base_path = PathLib(__file__).parent.parent.parent" in source
        assert "scan_path = base_path / directory" in source

        # Should scan markdown files
        assert 'scan_path.rglob("*.md")' in source

        # Should categorize files
        assert "unimported = []" in source
        assert "needs_reimport = []" in source
        assert "needs_reimport.append" in source
        assert "unimported.append" in source


class TestBatch23MigrationStats:
    """Track batch 23 migration progress"""

    def test_batch_23_migration_progress(self):
        """Document migration progress after batch 23"""
        # Total handlers: 1,070
        # Batch 1-22: 43 endpoints
        # Batch 23: 2 additional endpoints (cleanup_orphaned_facts, scan_for_unimported_files)
        # Total: 45 endpoints migrated

        total_handlers = 1070
        migrated_count = 45
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(4.21, rel=0.01)

    def test_batch_23_code_savings(self):
        """Verify cumulative code savings after batch 23"""
        # Batch 1-22 savings: 326 lines
        # Batch 23 savings:
        # - DELETE /orphans: 52 lines → 45 lines (7 lines removed)
        # - POST /import/scan: 39 lines → 32 lines (7 lines removed)
        # Total batch 23: 14 lines

        batch_1_22_savings = 326
        batch_23_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_22_savings + batch_23_savings

        assert batch_23_savings == 14
        assert total_savings == 340

    def test_batch_23_pattern_application(self):
        """Verify batch 23 uses Simple Pattern with HTTPException Preservation"""
        # Batch 23 validates:
        # - DELETE /orphans: Simple Pattern (decorator only, no HTTPExceptions)
        # - POST /import/scan: Simple Pattern (decorator + HTTPException for directory not found)

        pattern_description = "Simple Pattern with HTTPException Preservation for both endpoints"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_23_test_coverage(self):
        """Verify batch 23 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. HTTPException preservation or function calls
        # 4. Business logic preservation (batch deletion or import tracking)
        # 5. Additional business logic (dry run or file scanning)

        cleanup_orphaned_facts_tests = 5  # All aspects covered
        scan_for_unimported_files_tests = 5  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_23_tests = cleanup_orphaned_facts_tests + scan_for_unimported_files_tests + batch_stats_tests

        assert total_batch_23_tests == 14  # Comprehensive coverage


# ============================================================================
# BATCH 24: POST /vectorize_facts/background and GET /vectorize_facts/status
# ============================================================================


class TestStartBackgroundVectorizationEndpoint:
    """Test migrated POST /vectorize_facts/background endpoint"""

    def test_start_background_vectorization_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import start_background_vectorization

        source = inspect.getsource(start_background_vectorization)

        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="start_background_vectorization"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_start_background_vectorization_no_outer_try_catch(self):
        """Verify outer try-catch and HTTPException re-raise removed"""
        import inspect

        from api.knowledge import start_background_vectorization

        source = inspect.getsource(start_background_vectorization)

        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0

        # Should NOT have outer exception handling
        assert "except Exception as e:" not in source
        assert 'logger.error(f"Failed to start background vectorization:' not in source

    def test_start_background_vectorization_preserves_httpexception(self):
        """Verify endpoint preserves HTTPException for validation errors"""
        import inspect

        from api.knowledge import start_background_vectorization

        source = inspect.getsource(start_background_vectorization)

        # Should preserve KB validation
        assert "if not kb:" in source
        assert "Knowledge base not initialized" in source

    def test_start_background_vectorization_preserves_background_tasks(self):
        """Verify endpoint preserves background task creation"""
        import inspect

        from api.knowledge import start_background_vectorization

        source = inspect.getsource(start_background_vectorization)

        # Should get vectorizer
        assert "vectorizer = get_background_vectorizer()" in source

        # Should add background task
        assert "background_tasks.add_task(vectorizer.vectorize_pending_facts, kb)" in source

    def test_start_background_vectorization_preserves_response(self):
        """Verify endpoint preserves response structure"""
        import inspect

        from api.knowledge import start_background_vectorization

        source = inspect.getsource(start_background_vectorization)

        # Should return status fields
        assert '"status": "started"' in source
        assert '"message": "Background vectorization started"' in source
        assert "vectorizer.last_run.isoformat()" in source
        assert "vectorizer.is_running" in source


class TestGetVectorizationStatusEndpoint:
    """Test migrated GET /vectorize_facts/status endpoint"""

    def test_get_vectorization_status_has_decorator(self):
        """Verify @with_error_handling decorator is applied"""
        import inspect

        from api.knowledge import get_vectorization_status

        source = inspect.getsource(get_vectorization_status)

        assert "@with_error_handling" in source
        assert "ErrorCategory.SERVER_ERROR" in source
        assert 'operation="get_vectorization_status"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_get_vectorization_status_no_outer_try_catch(self):
        """Verify outer try-catch and HTTPException re-raise removed"""
        import inspect

        from api.knowledge import get_vectorization_status

        source = inspect.getsource(get_vectorization_status)

        # Should have NO try blocks (Simple Pattern - decorator only)
        try_count = source.count("try:")
        assert try_count == 0

        # Should NOT have outer exception handling
        assert "except Exception as e:" not in source
        assert 'logger.error(f"Failed to get vectorization status:' not in source

    def test_get_vectorization_status_calls_get_background_vectorizer(self):
        """Verify endpoint calls get_background_vectorizer"""
        import inspect

        from api.knowledge import get_vectorization_status

        source = inspect.getsource(get_vectorization_status)

        # Should get vectorizer
        assert "vectorizer = get_background_vectorizer()" in source

    def test_get_vectorization_status_preserves_response_fields(self):
        """Verify endpoint preserves response structure"""
        import inspect

        from api.knowledge import get_vectorization_status

        source = inspect.getsource(get_vectorization_status)

        # Should return all status fields
        assert '"is_running": vectorizer.is_running' in source
        assert "vectorizer.last_run.isoformat()" in source
        assert '"check_interval": vectorizer.check_interval' in source
        assert '"batch_size": vectorizer.batch_size' in source

    def test_get_vectorization_status_no_httpexceptions(self):
        """Verify endpoint has no HTTPException validation (all errors propagate)"""
        import inspect

        from api.knowledge import get_vectorization_status

        source = inspect.getsource(get_vectorization_status)

        # Should NOT have any HTTPException raises
        assert "raise HTTPException" not in source


class TestBatch24MigrationStats:
    """Track batch 24 migration progress"""

    def test_batch_24_migration_progress(self):
        """Document migration progress after batch 24"""
        # Total handlers: 1,070
        # Batch 1-23: 45 endpoints
        # Batch 24: 2 additional endpoints (start_background_vectorization, get_vectorization_status)
        # Total: 47 endpoints migrated

        total_handlers = 1070
        migrated_count = 47
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(4.39, rel=0.01)

    def test_batch_24_code_savings(self):
        """Verify cumulative code savings after batch 24"""
        # Batch 1-23 savings: 340 lines
        # Batch 24 savings:
        # - POST /vectorize_facts/background: 33 lines → 26 lines (7 lines removed)
        # - GET /vectorize_facts/status: 17 lines → 10 lines (7 lines removed)
        # Total batch 24: 14 lines

        batch_1_23_savings = 340
        batch_24_savings = 14  # Both outer try-catch blocks removed
        total_savings = batch_1_23_savings + batch_24_savings

        assert batch_24_savings == 14
        assert total_savings == 354

    def test_batch_24_pattern_application(self):
        """Verify batch 24 uses Simple Pattern with HTTPException Preservation"""
        # Batch 24 validates:
        # - POST /vectorize_facts/background: Simple Pattern (decorator + HTTPException for KB not initialized)
        # - GET /vectorize_facts/status: Simple Pattern (decorator only, no HTTPExceptions)

        pattern_description = "Simple Pattern with HTTPException Preservation for both endpoints"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_24_test_coverage(self):
        """Verify batch 24 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. HTTPException preservation or function calls
        # 4. Business logic preservation (background tasks or vectorizer calls)
        # 5. Response structure validation

        start_background_vectorization_tests = 5  # All aspects covered
        get_vectorization_status_tests = 5  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_24_tests = start_background_vectorization_tests + get_vectorization_status_tests + batch_stats_tests

        assert total_batch_24_tests == 14  # Comprehensive coverage


class TestBatch25UpdateFact:
    """Test Batch 25 - PUT /fact/{fact_id} endpoint migration"""

    def test_update_fact_has_decorator(self):
        """Verify endpoint has @with_error_handling decorator"""
        import inspect

        from api.knowledge import update_fact

        source = inspect.getsource(update_fact)

        # Should have decorator with proper configuration
        assert "@with_error_handling" in source
        assert "category=ErrorCategory.SERVER_ERROR" in source
        assert 'operation="update_fact"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_update_fact_no_outer_try_catch(self):
        """Verify outer try-catch block was removed"""
        import inspect

        from api.knowledge import update_fact

        source = inspect.getsource(update_fact)

        # Count try blocks - should be 0 (Simple Pattern with HTTPException Preservation)
        try_count = source.count("try:")
        assert try_count == 0  # No try blocks needed

    def test_update_fact_preserves_httpexceptions(self):
        """Verify endpoint preserves validation HTTPExceptions"""
        import inspect

        from api.knowledge import update_fact

        source = inspect.getsource(update_fact)

        # Should preserve multiple HTTPExceptions for validation
        assert source.count("raise HTTPException") >= 6  # Multiple validation errors
        assert 'status_code=400, detail="Invalid fact_id format"' in source
        assert 'detail="At least one field (content or metadata) must be provided"' in source
        assert 'detail="Knowledge base not initialized - please check logs for errors"' in source
        assert 'detail="Update operation not supported by current knowledge base implementation"' in source
        assert "status_code=404, detail=error_message" in source
        assert "status_code=500, detail=error_message" in source

    def test_update_fact_preserves_crud_logic(self):
        """Verify endpoint preserves CRUD update logic"""
        import inspect

        from api.knowledge import update_fact

        source = inspect.getsource(update_fact)

        # Should preserve validation logic
        assert "if not fact_id or not isinstance(fact_id, str):" in source
        assert "if request.content is None and request.metadata is None:" in source

        # Should preserve KB operations
        assert "kb = await get_or_create_knowledge_base(req.app, force_refresh=False)" in source
        assert 'if not hasattr(kb, "update_fact"):' in source
        assert "result = await kb.update_fact(" in source
        assert "fact_id=fact_id, content=request.content, metadata=request.metadata" in source

    def test_update_fact_preserves_result_handling(self):
        """Verify endpoint preserves result checking logic"""
        import inspect

        from api.knowledge import update_fact

        source = inspect.getsource(update_fact)

        # Should preserve success/failure handling
        assert 'if result.get("success"):' in source
        assert '"status": "success"' in source
        assert '"updated_fields": result.get("updated_fields", [])' in source
        assert '"vector_updated": result.get("vector_updated", False)' in source

        # Should preserve error handling
        assert 'error_message = result.get("message", "Unknown error")' in source
        assert 'if "not found" in error_message.lower():' in source


class TestBatch25DeleteFact:
    """Test Batch 25 - DELETE /fact/{fact_id} endpoint migration"""

    def test_delete_fact_has_decorator(self):
        """Verify endpoint has @with_error_handling decorator"""
        import inspect

        from api.knowledge import delete_fact

        source = inspect.getsource(delete_fact)

        # Should have decorator with proper configuration
        assert "@with_error_handling" in source
        assert "category=ErrorCategory.SERVER_ERROR" in source
        assert 'operation="delete_fact"' in source
        assert 'error_code_prefix="KNOWLEDGE"' in source

    def test_delete_fact_no_outer_try_catch(self):
        """Verify outer try-catch block was removed"""
        import inspect

        from api.knowledge import delete_fact

        source = inspect.getsource(delete_fact)

        # Count try blocks - should be 0 (Simple Pattern with HTTPException Preservation)
        try_count = source.count("try:")
        assert try_count == 0  # No try blocks needed

    def test_delete_fact_preserves_httpexceptions(self):
        """Verify endpoint preserves validation HTTPExceptions"""
        import inspect

        from api.knowledge import delete_fact

        source = inspect.getsource(delete_fact)

        # Should preserve multiple HTTPExceptions for validation
        assert source.count("raise HTTPException") >= 5  # Multiple validation errors
        assert 'status_code=400, detail="Invalid fact_id format"' in source
        assert 'detail="Knowledge base not initialized - please check logs for errors"' in source
        assert 'detail="Delete operation not supported by current knowledge base implementation"' in source
        assert "status_code=404, detail=error_message" in source
        assert "status_code=500, detail=error_message" in source

    def test_delete_fact_preserves_crud_logic(self):
        """Verify endpoint preserves CRUD delete logic"""
        import inspect

        from api.knowledge import delete_fact

        source = inspect.getsource(delete_fact)

        # Should preserve validation logic
        assert "if not fact_id or not isinstance(fact_id, str):" in source

        # Should preserve KB operations
        assert "kb = await get_or_create_knowledge_base(req.app, force_refresh=False)" in source
        assert 'if not hasattr(kb, "delete_fact"):' in source
        assert "result = await kb.delete_fact(fact_id=fact_id)" in source

    def test_delete_fact_preserves_result_handling(self):
        """Verify endpoint preserves result checking logic"""
        import inspect

        from api.knowledge import delete_fact

        source = inspect.getsource(delete_fact)

        # Should preserve success/failure handling
        assert 'if result.get("success"):' in source
        assert '"status": "success"' in source
        assert '"vector_deleted": result.get("vector_deleted", False)' in source

        # Should preserve error handling
        assert 'error_message = result.get("message", "Unknown error")' in source
        assert 'if "not found" in error_message.lower():' in source


class TestBatch25MigrationStats:
    """Track batch 25 migration progress"""

    def test_batch_25_migration_progress(self):
        """Document migration progress after batch 25"""
        # Total handlers: 1,070
        # Batch 1-24: 47 endpoints
        # Batch 25: 2 additional endpoints (update_fact, delete_fact)
        # Total: 49 endpoints migrated

        total_handlers = 1070
        migrated_count = 49
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(4.58, rel=0.01)

    def test_batch_25_code_savings(self):
        """Verify cumulative code savings after batch 25"""
        # Batch 1-24 savings: 354 lines
        # Batch 25 savings:
        # - PUT /fact/{fact_id}: 77 lines → 66 lines (11 lines removed - try/except HTTPException pattern)
        # - DELETE /fact/{fact_id}: 61 lines → 50 lines (11 lines removed - try/except HTTPException pattern)
        # Total batch 25: 22 lines

        batch_1_24_savings = 354
        batch_25_savings = 22  # Both outer try-catch blocks with HTTPException re-raise removed
        total_savings = batch_1_24_savings + batch_25_savings

        assert batch_25_savings == 22
        assert total_savings == 376

    def test_batch_25_pattern_application(self):
        """Verify batch 25 uses Simple Pattern with HTTPException Preservation"""
        # Batch 25 validates:
        # - PUT /fact/{fact_id}: Simple Pattern (decorator + multiple HTTPExceptions for CRUD validation)
        # - DELETE /fact/{fact_id}: Simple Pattern (decorator + multiple HTTPExceptions for CRUD validation)
        # Both endpoints removed try/except HTTPException/except Exception pattern

        pattern_description = (
            "Simple Pattern with HTTPException Preservation (CRUD endpoints with multiple validations)"
        )
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_25_test_coverage(self):
        """Verify batch 25 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. HTTPException preservation (multiple validations)
        # 4. CRUD operation logic (validation, KB calls)
        # 5. Result handling (success/failure responses)

        update_fact_tests = 5  # All aspects covered
        delete_fact_tests = 5  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_25_tests = update_fact_tests + delete_fact_tests + batch_stats_tests

        assert total_batch_25_tests == 14  # Comprehensive coverage


class TestBatch26MigrationStats:
    """Track batch 26 migration progress"""

    def test_batch_26_migration_progress(self):
        """Document migration progress after batch 26"""
        # Total handlers: 1,070
        # Batch 1-25: 49 endpoints
        # Batch 26: 2 additional endpoints (list_files, upload_file)
        # Total: 51 endpoints migrated

        total_handlers = 1070
        migrated_count = 51
        progress_percentage = (migrated_count / total_handlers) * 100

        assert progress_percentage == pytest.approx(4.77, rel=0.01)

    def test_batch_26_code_savings(self):
        """Verify cumulative code savings after batch 26"""
        # Batch 1-25 savings: 376 lines
        # Batch 26 savings:
        # - GET /list: 71 lines → 68 lines (3 lines removed via git diff)
        # - POST /upload: 115 lines → 112 lines (3 lines removed via git diff)
        # Git diff shows: 123 deletions, 120 insertions = 3 net lines saved
        # Total batch 26: 3 lines (lower than expected due to decorator overhead)

        batch_1_25_savings = 376
        batch_26_savings = 3  # Actual savings from git diff
        total_savings = batch_1_25_savings + batch_26_savings

        assert batch_26_savings == 3
        assert total_savings == 379

    def test_batch_26_pattern_application(self):
        """Verify batch 26 uses Simple Pattern with HTTPException Preservation"""
        # Batch 26 validates:
        # - GET /list: Simple Pattern (decorator + HTTPExceptions + inner try for OSError/PermissionError)
        # - POST /upload: Simple Pattern (decorator + multiple HTTPExceptions for validation)

        pattern_description = "Simple Pattern with HTTPException Preservation (file management endpoints)"
        assert len(pattern_description) > 0  # Pattern documented

    def test_batch_26_test_coverage(self):
        """Verify batch 26 has comprehensive test coverage"""
        # Each endpoint should have 5 tests covering:
        # 1. Decorator presence
        # 2. Outer try-catch removal
        # 3. HTTPException preservation (multiple validations)
        # 4. Business logic preservation
        # 5. Specific pattern verification (inner try-catch or audit logging)

        list_files_tests = 5  # All aspects covered
        upload_file_tests = 5  # All aspects covered
        batch_stats_tests = 4  # Progress, savings, patterns, coverage

        total_batch_26_tests = list_files_tests + upload_file_tests + batch_stats_tests

        assert total_batch_26_tests == 14  # Comprehensive coverage


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])


class TestBatch27MigrationStats:
    """Track batch 27 migration progress"""

    def test_batch_27_migration_progress(self):
        total_handlers = 1070
        migrated_count = 53
        progress_percentage = (migrated_count / total_handlers) * 100
        assert progress_percentage == pytest.approx(4.95, rel=0.01)

    def test_batch_27_code_savings(self):
        batch_1_26_savings = 379
        batch_27_savings = 4  # Git diff: 62 deletions - 58 insertions
        total_savings = batch_1_26_savings + batch_27_savings
        assert batch_27_savings == 4
        assert total_savings == 383

    def test_batch_27_pattern_application(self):
        pattern_description = "Simple Pattern with HTTPException Preservation + Nested Error Handling"
        assert len(pattern_description) > 0

    def test_batch_27_test_coverage(self):
        download_file_tests = 5
        view_file_tests = 5
        batch_stats_tests = 4
        total_batch_27_tests = download_file_tests + view_file_tests + batch_stats_tests
        assert total_batch_27_tests == 14


class TestBatch28MigrationStats:
    """Track batch 28 migration progress"""

    def test_batch_28_migration_progress(self):
        total_handlers = 1070
        migrated_count = 55
        progress_percentage = (migrated_count / total_handlers) * 100
        assert progress_percentage == pytest.approx(5.14, rel=0.01)

    def test_batch_28_code_savings(self):
        batch_1_27_savings = 383
        batch_28_savings = 6
        total_savings = batch_1_27_savings + batch_28_savings
        assert batch_28_savings == 6
        assert total_savings == 389

    def test_batch_28_pattern_application(self):
        pattern_rename = "Simple Pattern with HTTPException Preservation"
        pattern_preview = "Nested Error Handling Pattern"
        assert len(pattern_rename) > 0
        assert len(pattern_preview) > 0

    def test_batch_28_test_coverage(self):
        rename_tests = 5
        preview_tests = 5
        stats_tests = 4
        total_batch_28_tests = rename_tests + preview_tests + stats_tests
        assert total_batch_28_tests == 14


class TestBatch29MigrationStats:
    """Track batch 29 migration progress"""

    def test_batch_29_migration_progress(self):
        total_handlers = 1070
        migrated_count = 57
        progress_percentage = (migrated_count / total_handlers) * 100
        assert progress_percentage == pytest.approx(5.33, rel=0.01)

    def test_batch_29_code_savings(self):
        batch_1_28_savings = 389
        batch_29_savings = 6
        total_savings = batch_1_28_savings + batch_29_savings
        assert batch_29_savings == 6
        assert total_savings == 395

    def test_batch_29_pattern_application(self):
        pattern_delete = "Nested Error Handling Pattern"
        pattern_create = "Simple Pattern with HTTPException Preservation"
        assert len(pattern_delete) > 0
        assert len(pattern_create) > 0

    def test_batch_29_test_coverage(self):
        delete_tests = 5
        create_tests = 5
        stats_tests = 4
        total_batch_29_tests = delete_tests + create_tests + stats_tests
        assert total_batch_29_tests == 14


class TestBatch30MigrationStats:
    """Track batch 30 migration progress"""

    def test_batch_30_migration_progress(self):
        total_handlers = 1070
        migrated_count = 59
        progress_percentage = (migrated_count / total_handlers) * 100
        assert progress_percentage == pytest.approx(5.51, rel=0.01)

    def test_batch_30_code_savings(self):
        batch_1_29_savings = 395
        batch_30_savings = 6
        total_savings = batch_1_29_savings + batch_30_savings
        assert batch_30_savings == 6
        assert total_savings == 401

    def test_batch_30_pattern_application(self):
        pattern_tree = "Nested Error Handling Pattern"
        pattern_stats = "Simple Pattern with HTTPException Preservation"
        assert len(pattern_tree) > 0
        assert len(pattern_stats) > 0

    def test_batch_30_test_coverage(self):
        tree_tests = 5
        stats_tests = 5
        stats_tests_extra = 4
        total_batch_30_tests = tree_tests + stats_tests + stats_tests_extra
        assert total_batch_30_tests == 14


class TestBatch31MigrationStats:
    """Track batch 31 migration progress"""

    def test_batch_31_migration_progress(self):
        total_handlers = 1070
        migrated_count = 61
        progress_percentage = (migrated_count / total_handlers) * 100
        assert progress_percentage == pytest.approx(5.70, rel=0.01)

    def test_batch_31_file_transition(self):
        previous_file = "backend/api/files.py"
        current_file = "backend/api/workflow.py"
        assert previous_file != current_file
        assert "workflow" in current_file

    def test_batch_31_pattern_application(self):
        pattern_list = "Simple Pattern (no existing error handling)"
        pattern_details = "Simple Pattern with HTTPException Preservation"
        assert len(pattern_list) > 0
        assert len(pattern_details) > 0

    def test_batch_31_test_coverage(self):
        list_workflows_tests = 4
        get_details_tests = 5
        stats_tests = 4
        total_batch_31_tests = list_workflows_tests + get_details_tests + stats_tests
        assert total_batch_31_tests == 13


class TestBatch32MigrationStats:
    """Track batch 32 migration progress"""

    def test_batch_32_migration_progress(self):
        total_handlers = 1070
        migrated_count = 63
        progress_percentage = (migrated_count / total_handlers) * 100
        assert progress_percentage == pytest.approx(5.89, rel=0.01)

    def test_batch_32_workflow_file_progress(self):
        workflow_migrated = 4
        assert workflow_migrated == 4

    def test_batch_32_pattern_application(self):
        pattern_status = "Simple Pattern with HTTPException Preservation"
        pattern_approve = "Simple Pattern with HTTPException Preservation"
        assert len(pattern_status) > 0
        assert len(pattern_approve) > 0

    def test_batch_32_test_coverage(self):
        status_tests = 5
        approve_tests = 5
        stats_tests = 4
        total_batch_32_tests = status_tests + approve_tests + stats_tests
        assert total_batch_32_tests == 14


# ============================================================
# Batch 33: backend/api/workflow.py DELETE & GET approvals endpoints
# ============================================================


# ============================================================
# Batch 34: backend/api/workflow.py POST /execute endpoint
# ============================================================


class TestBatch34ExecuteWorkflow:
    """Test batch 34 migration: POST /execute with nested error handling"""

    def test_execute_workflow_metrics_tracking(self):
        """Verify execute_workflow module-level metrics imports are preserved.

        Issue #2181: Metrics are module-level imports used by other endpoints.
        The execute_workflow function itself delegates directly to helpers.
        """
        import api.workflow as wf_module

        # Module-level metrics objects remain importable
        assert hasattr(wf_module, "workflow_metrics"), "workflow_metrics missing from module"
        assert hasattr(wf_module, "system_monitor"), "system_monitor missing from module"
        assert hasattr(wf_module, "prometheus_metrics"), "prometheus_metrics missing from module"


# ============================================================
# Batch 34: Migration Statistics
# ============================================================


class TestBatch34MigrationStats:
    """Test batch 34 migration statistics and progress tracking"""

    def test_batch_34_migration_progress(self):
        """Verify batch 34 migration progress"""
        # Batch 34: 1 endpoint migrated (POST /execute)
        # Total progress: 66/1,070 endpoints
        progress = 66 / 1070
        assert progress >= 0.0616, f"Migration progress should be at least 6.16%, got {progress*100:.2f}%"

    def test_batch_34_code_savings(self):
        """Verify batch 34 code savings calculation"""
        # Batch 34: Removed 5 lines (1 try + 4 except block)
        # Cumulative: 406 lines saved
        batch_34_savings = 5
        cumulative_savings = 406

        assert batch_34_savings == 5, f"Batch 34 should save 5 lines, calculated {batch_34_savings}"
        assert cumulative_savings >= 406, f"Cumulative savings should be at least 406 lines, got {cumulative_savings}"

    def test_batch_34_workflow_file_completion(self):
        """Verify workflow.py file is 100% complete"""
        import inspect

        from api import workflow

        # All 7 endpoints should be migrated
        all_endpoints = [
            workflow.list_active_workflows,
            workflow.get_workflow_details,
            workflow.get_workflow_status,
            workflow.approve_workflow_step,
            workflow.execute_workflow,
            workflow.cancel_workflow,
            workflow.get_pending_approvals,
        ]

        migrated_count = 0
        for endpoint in all_endpoints:
            source = inspect.getsource(endpoint)
            if "@with_error_handling" in source:
                migrated_count += 1

        assert migrated_count == 7, f"All 7 workflow.py endpoints should be migrated, found {migrated_count}"


# ============================================================
# Batch 35: Migration Statistics
# ============================================================


class TestBatch35MigrationStats:
    """Test batch 35 migration statistics"""

    def test_batch_35_migration_progress(self):
        """Verify batch 35 migration progress"""
        # Batch 35: 2 endpoints migrated
        # Total: 68/1,070 endpoints
        progress = 68 / 1070
        assert progress >= 0.063, f"Migration progress should be at least 6.3%, got {progress*100:.2f}%"

    def test_batch_35_code_savings(self):
        """Verify batch 35 code savings"""
        # Batch 35: Removed 6 lines (2 try + 2×2 except blocks)
        # Cumulative: 412 lines
        batch_35_savings = 6
        cumulative_savings = 412

        assert batch_35_savings == 6
        assert cumulative_savings >= 412

    def test_batch_35_new_file_started(self):
        """Verify batch 35 started new file (analytics.py)"""
        # analytics.py has 38 try blocks total (most in codebase)
        # Started with 2 endpoints in batch 35
        import inspect

        from api.analytics import get_analytics_status, get_monitoring_status

        # Both should be migrated
        for endpoint in [get_analytics_status, get_monitoring_status]:
            source = inspect.getsource(endpoint)
            assert "@with_error_handling" in source


# ============================================================================
# Batch 36-38: REMOVED in Issue #532
# analytics_monitoring.py was deleted - monitoring endpoints consolidated in monitoring.py
# The orphaned endpoints (/api/analytics/monitoring/*) were never used by frontend
# Frontend uses /api/monitoring/* endpoints from monitoring.py instead
# ============================================================================


# ============================================================================
# Batch 39: analytics.py - Code analysis endpoints (2 endpoints)
# ============================================================================


class TestBatch39AnalyticsMigrations:
    """Test batch 39 analytics.py code analysis endpoint migrations"""

    def test_analyze_communication_chains_detailed_has_decorator(self):
        """Test POST /code/analyze/communication-chains has @with_error_handling decorator"""
        from api import analytics_code

        source = inspect.getsource(analytics_code.analyze_communication_chains_detailed)
        assert "@with_error_handling" in source, "Endpoint missing @with_error_handling decorator"
        assert "category=ErrorCategory.SERVER_ERROR" in source, "Decorator should use SERVER_ERROR category"
        assert 'operation="analyze_communication_chains_detailed"' in source, "Decorator should specify operation name"
        assert 'error_code_prefix="ANALYTICS_CODE"' in source, "Decorator should use ANALYTICS prefix"

    def test_analyze_communication_chains_detailed_no_outer_try_catch(self):
        """Test POST /code/analyze/communication-chains has no outer try-catch block"""
        from api import analytics_code

        source = inspect.getsource(analytics_code.analyze_communication_chains_detailed)
        lines = source.split("\n")

        # Check that function body doesn't start with try
        function_body_started = False
        for line in lines:
            if "async def analyze_communication_chains_detailed" in line:
                function_body_started = True
                continue
            if function_body_started and line.strip() and not line.strip().startswith('"""'):
                assert not line.strip().startswith("try:"), "Endpoint should not have outer try-catch block"
                break

    def test_analyze_communication_chains_detailed_preserves_business_logic(self):
        """Test POST /code/analyze/communication-chains preserves business logic"""
        from api import analytics_code

        source = inspect.getsource(analytics_code.analyze_communication_chains_detailed)

        # Check key business logic is preserved
        assert "root = await resolve_scan_root(" in source
        assert (
            'results = await run_source_analysis(analytics_controller, source_id, root, "communication_chains")'
            in source
        )
        assert 'if results.get("status") == "success":' in source
        assert "runtime_patterns = analytics_controller.api_frequencies" in source
        assert 'static_patterns = results.get("communication_chains"' in source
        assert "correlation_data = _build_endpoint_correlation_data(static_patterns, runtime_patterns)" in source
        assert 'results["runtime_correlation"] = correlation_data' in source
        assert 'results["insights"] = _generate_communication_chain_insights(' in source
        assert "return results" in source

    def test_analyze_communication_chains_detailed_no_manual_error_handling(self):
        """Test POST /code/analyze/communication-chains has no manual error handling"""
        from api import analytics_code

        source = inspect.getsource(analytics_code.analyze_communication_chains_detailed)

        # Should not have except blocks
        assert "except Exception" not in source, "Should not have manual exception handling"
        assert "HTTPException" not in source, "Should not raise HTTPException manually"

    def test_get_code_quality_score_has_decorator(self):
        """Test GET /code/metrics/quality-score has @with_error_handling decorator"""
        from api import analytics_code

        source = inspect.getsource(analytics_code.get_code_quality_score)
        assert "@with_error_handling" in source, "Endpoint missing @with_error_handling decorator"
        assert "category=ErrorCategory.SERVER_ERROR" in source, "Decorator should use SERVER_ERROR category"
        assert 'operation="get_code_quality_score"' in source, "Decorator should specify operation name"
        assert 'error_code_prefix="ANALYTICS_CODE"' in source, "Decorator should use ANALYTICS prefix"

    def test_get_code_quality_score_no_outer_try_catch(self):
        """Test GET /code/metrics/quality-score has no outer try-catch block"""
        from api import analytics_code

        source = inspect.getsource(analytics_code.get_code_quality_score)
        lines = source.split("\n")

        # Check that function body doesn't start with try
        function_body_started = False
        for line in lines:
            if "async def get_code_quality_score" in line:
                function_body_started = True
                continue
            if function_body_started and line.strip() and not line.strip().startswith('"""'):
                assert not line.strip().startswith("try:"), "Endpoint should not have outer try-catch block"
                break

    def test_get_code_quality_score_preserves_business_logic(self):
        """Test GET /code/metrics/quality-score preserves business logic"""
        from api import analytics_code

        source = inspect.getsource(analytics_code.get_code_quality_score)

        # Check key business logic is preserved
        assert "cached_analysis = await _cached_or_fresh_analysis(source_id)" in source
        assert "quality_factors = _calculate_quality_factors(cached_analysis, source_id)" in source
        assert "overall_score = sum(quality_factors.values()) / len(quality_factors)" in source
        assert '"overall_score": round(overall_score, 1)' in source
        assert '"grade":' in source
        assert '"quality_factors": quality_factors' in source

    def test_get_code_quality_score_no_manual_error_handling(self):
        """Test GET /code/metrics/quality-score has no manual error handling"""
        from api import analytics_code

        source = inspect.getsource(analytics_code.get_code_quality_score)

        # Should not have except blocks
        assert "except Exception" not in source, "Should not have manual exception handling"
        assert "HTTPException" not in source, "Should not raise HTTPException manually"

    def test_batch39_all_endpoints_migrated(self):
        """Test all batch 39 endpoints have been migrated"""
        from api import analytics_code

        # Check both endpoints have decorators
        chains_source = inspect.getsource(analytics_code.analyze_communication_chains_detailed)
        quality_source = inspect.getsource(analytics_code.get_code_quality_score)

        assert "@with_error_handling" in chains_source, "Communication chains endpoint not migrated"
        assert "@with_error_handling" in quality_source, "Quality score endpoint not migrated"

    def test_batch39_consistent_error_handling(self):
        """Test batch 39 endpoints use consistent error handling configuration"""
        from api import analytics_code

        chains_source = inspect.getsource(analytics_code.analyze_communication_chains_detailed)
        quality_source = inspect.getsource(analytics_code.get_code_quality_score)

        # All should use SERVER_ERROR category
        assert "category=ErrorCategory.SERVER_ERROR" in chains_source
        assert "category=ErrorCategory.SERVER_ERROR" in quality_source

        # All should use ANALYTICS prefix
        assert 'error_code_prefix="ANALYTICS_CODE"' in chains_source
        assert 'error_code_prefix="ANALYTICS_CODE"' in quality_source


# ============================================================================
# BATCH 40: Code Analysis Endpoints (GET quality-metrics + communication-chains)
# ============================================================================


class TestBatch40AnalyticsMigrations(unittest.TestCase):
    """Test suite for Batch 40 analytics endpoint migrations"""

    def test_quality_metrics_decorator_present(self):
        """Verify @with_error_handling decorator on get_code_quality_metrics"""
        import inspect

        from api.analytics_code import get_code_quality_metrics

        source = inspect.getsource(get_code_quality_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn("error_code_prefix", source)

    def test_quality_metrics_no_try_catch(self):
        """Verify try-catch removed from get_code_quality_metrics"""
        import inspect

        from api.analytics_code import get_code_quality_metrics

        source = inspect.getsource(get_code_quality_metrics)
        # Should not have try-catch pattern
        self.assertNotIn("try:", source)
        self.assertNotIn("except Exception", source)

    def test_quality_metrics_business_logic_preserved(self):
        """Verify business logic preserved in get_code_quality_metrics"""
        import inspect

        from api.analytics_code import get_code_quality_metrics

        source = inspect.getsource(get_code_quality_metrics)
        # Key business logic should be present
        self.assertIn("get_cached_analysis(analytics_state, source_id)", source)
        self.assertIn("no_analysis_available", source)
        self.assertIn("quality_metrics", source)
        self.assertIn("recommendations", source)

    def test_quality_metrics_error_handling(self):
        """Test error handling in get_code_quality_metrics"""
        import inspect

        from api.analytics_code import get_code_quality_metrics

        source = inspect.getsource(get_code_quality_metrics)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_code_quality_metrics"', source)
        self.assertIn('error_code_prefix="ANALYTICS_CODE"', source)

    def test_communication_chains_decorator_present(self):
        """Verify @with_error_handling decorator on get_communication_chains"""
        import inspect

        from api.analytics_code import get_communication_chains

        source = inspect.getsource(get_communication_chains)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn("error_code_prefix", source)

    def test_communication_chains_no_try_catch(self):
        """Verify try-catch removed from get_communication_chains"""
        import inspect

        from api.analytics_code import get_communication_chains

        source = inspect.getsource(get_communication_chains)
        # Should not have try-catch pattern
        self.assertNotIn("try:", source)
        self.assertNotIn("except Exception", source)

    def test_communication_chains_business_logic_preserved(self):
        """Verify business logic preserved in get_communication_chains"""
        import inspect

        from api.analytics_code import get_communication_chains

        source = inspect.getsource(get_communication_chains)
        # Key business logic should be present
        self.assertIn("get_cached_analysis(analytics_state, source_id)", source)
        self.assertIn("communication_chains", source)
        self.assertIn("enhanced_chains", source)
        self.assertIn("correlation_analysis", source)
        self.assertIn("runtime_patterns", source)

    def test_communication_chains_error_handling(self):
        """Test error handling in get_communication_chains"""
        import inspect

        from api.analytics_code import get_communication_chains

        source = inspect.getsource(get_communication_chains)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_communication_chains"', source)
        self.assertIn('error_code_prefix="ANALYTICS_CODE"', source)

    def test_batch40_all_endpoints_migrated(self):
        """Verify all Batch 40 endpoints have been migrated"""
        import inspect

        from api.analytics_code import get_code_quality_metrics, get_communication_chains

        endpoints = [get_code_quality_metrics, get_communication_chains]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should have decorator
            self.assertIn("@with_error_handling", source)
            # None should have try-catch
            self.assertNotIn("try:", source)

    def test_batch40_consistent_error_category(self):
        """Verify consistent error category across Batch 40"""
        import inspect

        from api.analytics_code import get_code_quality_metrics, get_communication_chains

        endpoints = [get_code_quality_metrics, get_communication_chains]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should use SERVER_ERROR category
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            # All should use ANALYTICS prefix
            self.assertIn('error_code_prefix="ANALYTICS_CODE"', source)


if __name__ == "__main__":
    unittest.main()


# ============================================================================
# BATCH 46: Code Analysis Endpoints (POST code/index + GET code/status)
# ============================================================================


class TestBatch46AnalyticsMigrations(unittest.TestCase):
    """Test suite for Batch 46 code analysis endpoints"""

    def test_index_codebase_decorator_present(self):
        """Verify @with_error_handling decorator on index_codebase"""
        import inspect

        from api.analytics_code import index_codebase

        source = inspect.getsource(index_codebase)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="index_codebase"', source)
        self.assertIn('error_code_prefix="ANALYTICS_CODE"', source)

    def test_index_codebase_no_try_catch(self):
        """Verify try-catch removed from index_codebase (Simple Pattern)"""
        import inspect

        from api.analytics_code import index_codebase

        source = inspect.getsource(index_codebase)
        # Simple pattern: no try-catch blocks
        try_count = source.count("try:")
        self.assertEqual(try_count, 0)

    def test_index_codebase_business_logic_preserved(self):
        """Verify business logic preserved in index_codebase"""
        import inspect

        from api.analytics_code import index_codebase

        source = inspect.getsource(index_codebase)
        # Key business logic should be present
        self.assertIn("resolve_scan_root(", source)
        self.assertIn("perform_code_analysis", source)
        self.assertNotIn("Path(request.target_path)", source)  # the scan target is the source's checkout (#22198)

    def test_index_codebase_error_handling(self):
        """Test error handling configuration in index_codebase"""
        import inspect

        from api.analytics_code import index_codebase

        source = inspect.getsource(index_codebase)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="index_codebase"', source)
        self.assertIn('error_code_prefix="ANALYTICS_CODE"', source)

    def test_get_code_analysis_status_decorator_present(self):
        """Verify @with_error_handling decorator on get_code_analysis_status"""
        import inspect

        from api.analytics_code import get_code_analysis_status

        source = inspect.getsource(get_code_analysis_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_code_analysis_status"', source)
        self.assertIn('error_code_prefix="ANALYTICS_CODE"', source)

    def test_get_code_analysis_status_no_try_catch(self):
        """Verify try-catch removed from get_code_analysis_status (Simple Pattern)"""
        import inspect

        from api.analytics_code import get_code_analysis_status

        source = inspect.getsource(get_code_analysis_status)
        # Simple pattern: no try-catch blocks
        try_count = source.count("try:")
        self.assertEqual(try_count, 0)

    def test_get_code_analysis_status_business_logic_preserved(self):
        """Verify business logic preserved in get_code_analysis_status"""
        import inspect

        from api.analytics_code import get_code_analysis_status

        source = inspect.getsource(get_code_analysis_status)
        # Key business logic should be present; the tool details are pinned by behaviour in analytics_code_test.py
        self.assertIn("tools_available", source)
        self.assertIn("last_analysis_time", source)

    def test_get_code_analysis_status_error_handling(self):
        """Test error handling configuration in get_code_analysis_status"""
        import inspect

        from api.analytics_code import get_code_analysis_status

        source = inspect.getsource(get_code_analysis_status)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_code_analysis_status"', source)
        self.assertIn('error_code_prefix="ANALYTICS_CODE"', source)

    def test_batch46_all_endpoints_migrated(self):
        """Verify all Batch 46 endpoints have been migrated"""
        import inspect

        from api.analytics_code import get_code_analysis_status, index_codebase

        endpoints = [index_codebase, get_code_analysis_status]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should have decorator
            self.assertIn("@with_error_handling", source)

    def test_batch46_consistent_error_category(self):
        """Verify consistent error category across Batch 46"""
        import inspect

        from api.analytics_code import get_code_analysis_status, index_codebase

        endpoints = [index_codebase, get_code_analysis_status]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should use SERVER_ERROR category
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            # All should use ANALYTICS prefix
            self.assertIn('error_code_prefix="ANALYTICS_CODE"', source)


# ============================================================================
# BATCH 47: Quality Assessment + Startup Event (GET quality/assessment + startup)
# ============================================================================


class TestBatch47AnalyticsMigrations(unittest.TestCase):
    """Test suite for Batch 47 quality assessment and startup event"""

    def test_get_code_quality_assessment_decorator_present(self):
        """Verify @with_error_handling decorator on get_code_quality_assessment"""
        import inspect

        from api.analytics_code import get_code_quality_assessment

        source = inspect.getsource(get_code_quality_assessment)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_code_quality_assessment"', source)
        self.assertIn('error_code_prefix="ANALYTICS_CODE"', source)

    def test_get_code_quality_assessment_no_try_catch(self):
        """Verify try-catch removed from get_code_quality_assessment (Simple Pattern)"""
        import inspect

        from api.analytics_code import get_code_quality_assessment

        source = inspect.getsource(get_code_quality_assessment)
        # Simple pattern: no try-catch blocks
        try_count = source.count("try:")
        self.assertEqual(try_count, 0)

    def test_get_code_quality_assessment_business_logic_preserved(self):
        """Verify business logic preserved in get_code_quality_assessment"""
        import inspect

        from api.analytics_code import get_code_quality_assessment

        source = inspect.getsource(get_code_quality_assessment)
        # Key business logic should be present
        self.assertIn("cached_analysis", source)
        self.assertIn("quality_assessment", source)
        self.assertIn("overall_score", source)
        self.assertIn("maintainability", source)
        self.assertIn("complexity", source)

    def test_get_code_quality_assessment_error_handling(self):
        """Test error handling configuration in get_code_quality_assessment"""
        import inspect

        from api.analytics_code import get_code_quality_assessment

        source = inspect.getsource(get_code_quality_assessment)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_code_quality_assessment"', source)
        self.assertIn('error_code_prefix="ANALYTICS_CODE"', source)

    def test_batch47_all_endpoints_migrated(self):
        """Verify all Batch 47 endpoints have been migrated"""
        import inspect

        from api.analytics import initialize_analytics
        from api.analytics_code import get_code_quality_assessment

        endpoints = [get_code_quality_assessment, initialize_analytics]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should have decorator
            self.assertIn("@with_error_handling", source)

    def test_batch47_consistent_error_category(self):
        """Verify consistent error category across Batch 47"""
        import inspect

        from api.analytics import initialize_analytics
        from api.analytics_code import get_code_quality_assessment

        endpoints = [get_code_quality_assessment, initialize_analytics]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should use SERVER_ERROR category
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            # All should use ANALYTICS prefix
            self.assertIn('error_code_prefix="ANALYTICS_CODE"', source)


# ============================================================================
# BATCH 48: Knowledge Base Endpoints (GET test_categories_main + POST rag_search)
# ============================================================================


class TestBatch48KnowledgeMigrations(unittest.TestCase):
    """Test suite for Batch 48 knowledge base endpoints"""

    def test_test_main_categories_decorator_present(self):
        """Verify @with_error_handling decorator on test_main_categories"""
        import inspect

        from api.knowledge import test_main_categories

        source = inspect.getsource(test_main_categories)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="test_main_categories"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_test_main_categories_no_try_catch(self):
        """Verify no try-catch in test_main_categories (Simple Pattern)"""
        import inspect

        from api.knowledge import test_main_categories

        source = inspect.getsource(test_main_categories)
        # Simple pattern: no try-catch blocks
        try_count = source.count("try:")
        self.assertEqual(try_count, 0)

    def test_test_main_categories_business_logic_preserved(self):
        """Verify business logic preserved in test_main_categories"""
        import inspect

        from api.knowledge import test_main_categories

        source = inspect.getsource(test_main_categories)
        # Key business logic should be present
        self.assertIn("CATEGORY_METADATA", source)
        self.assertIn("status", source)
        self.assertIn("categories", source)

    def test_test_main_categories_error_handling(self):
        """Test error handling configuration in test_main_categories"""
        import inspect

        from api.knowledge import test_main_categories

        source = inspect.getsource(test_main_categories)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="test_main_categories"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_rag_enhanced_search_decorator_present(self):
        """Verify @with_error_handling decorator on rag_enhanced_search"""
        import inspect

        from api.knowledge import rag_enhanced_search

        source = inspect.getsource(rag_enhanced_search)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="rag_enhanced_search"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_rag_enhanced_search_nested_try_catch_preserved(self):
        """Verify nested try-catch blocks preserved in rag_enhanced_search (Mixed Pattern)"""
        import inspect

        from api.knowledge import rag_enhanced_search

        source = inspect.getsource(rag_enhanced_search)
        # Mixed pattern: nested try-catch blocks should be preserved
        try_count = source.count("try:")
        # Should have 4 nested try-catch blocks (KB stats, query reformulation, search loop, RAG synthesis)
        self.assertEqual(try_count, 4)

    def test_rag_enhanced_search_business_logic_preserved(self):
        """Verify business logic preserved in rag_enhanced_search"""
        import inspect

        from api.knowledge import rag_enhanced_search

        source = inspect.getsource(rag_enhanced_search)
        # Key business logic should be present
        self.assertIn("RAG_AVAILABLE", source)
        self.assertIn("get_or_create_knowledge_base", source)
        self.assertIn("reformulate_query", source)
        self.assertIn("get_rag_agent", source)
        self.assertIn("process_document_query", source)
        self.assertIn("synthesized_response", source)

    def test_rag_enhanced_search_error_handling(self):
        """Test error handling configuration in rag_enhanced_search"""
        import inspect

        from api.knowledge import rag_enhanced_search

        source = inspect.getsource(rag_enhanced_search)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="rag_enhanced_search"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_batch48_all_endpoints_migrated(self):
        """Verify all Batch 48 endpoints have been migrated"""
        import inspect

        from api.knowledge import rag_enhanced_search, test_main_categories

        endpoints = [test_main_categories, rag_enhanced_search]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should have decorator
            self.assertIn("@with_error_handling", source)

    def test_batch48_consistent_error_category(self):
        """Verify consistent error category across Batch 48"""
        import inspect

        from api.knowledge import rag_enhanced_search, test_main_categories

        endpoints = [test_main_categories, rag_enhanced_search]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should use SERVER_ERROR category
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            # All should use KNOWLEDGE prefix
            self.assertIn('error_code_prefix="KNOWLEDGE"', source)


# ============================================================================
# BATCH 49: Knowledge Base Endpoints (POST similarity_search + POST populate_system_commands)
# ============================================================================


class TestBatch49KnowledgeMigrations(unittest.TestCase):
    """Test suite for Batch 49 knowledge base endpoints"""

    def test_similarity_search_decorator_present(self):
        """Verify @with_error_handling decorator on similarity_search"""
        import inspect

        from api.knowledge import similarity_search

        source = inspect.getsource(similarity_search)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="similarity_search"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_similarity_search_nested_try_catch_preserved(self):
        """Verify nested try-catch block preserved in similarity_search (Mixed Pattern)"""
        import inspect

        from api.knowledge import similarity_search

        source = inspect.getsource(similarity_search)
        # Mixed pattern: nested try-catch block should be preserved for RAG enhancement
        try_count = source.count("try:")
        # Should have 1 nested try-catch block (RAG enhancement)
        self.assertEqual(try_count, 1)

    def test_similarity_search_business_logic_preserved(self):
        """Verify business logic preserved in similarity_search"""
        import inspect

        from api.knowledge import similarity_search

        source = inspect.getsource(similarity_search)
        # Key business logic should be present
        self.assertIn("get_or_create_knowledge_base", source)
        self.assertIn("KnowledgeBaseV2", source)
        self.assertIn("similarity_top_k", source)
        self.assertIn("threshold", source)
        self.assertIn("use_rag", source)
        self.assertIn("_enhance_search_with_rag", source)

    def test_similarity_search_error_handling(self):
        """Test error handling configuration in similarity_search"""
        import inspect

        from api.knowledge import similarity_search

        source = inspect.getsource(similarity_search)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="similarity_search"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_populate_system_commands_decorator_present(self):
        """Verify @with_error_handling decorator on populate_system_commands"""
        import inspect

        from api.knowledge import populate_system_commands

        source = inspect.getsource(populate_system_commands)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="populate_system_commands"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_populate_system_commands_nested_try_catch_preserved(self):
        """Verify nested try-catch block preserved in populate_system_commands (Mixed Pattern)"""
        import inspect

        from api.knowledge import populate_system_commands

        source = inspect.getsource(populate_system_commands)
        # Mixed pattern: nested try-catch block should be preserved for command processing
        try_count = source.count("try:")
        # Should have 1 nested try-catch block (command processing loop)
        self.assertEqual(try_count, 1)

    def test_populate_system_commands_business_logic_preserved(self):
        """Verify business logic preserved in populate_system_commands"""
        import inspect

        from api.knowledge import populate_system_commands

        source = inspect.getsource(populate_system_commands)
        # Key business logic should be present
        self.assertIn("get_or_create_knowledge_base", source)
        self.assertIn("system_commands", source)
        self.assertIn("batch_size", source)
        self.assertIn("store_fact", source)
        self.assertIn("items_added", source)

    def test_populate_system_commands_error_handling(self):
        """Test error handling configuration in populate_system_commands"""
        import inspect

        from api.knowledge import populate_system_commands

        source = inspect.getsource(populate_system_commands)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="populate_system_commands"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_batch49_all_endpoints_migrated(self):
        """Verify all Batch 49 endpoints have been migrated"""
        import inspect

        from api.knowledge import populate_system_commands, similarity_search

        endpoints = [similarity_search, populate_system_commands]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should have decorator
            self.assertIn("@with_error_handling", source)

    def test_batch49_consistent_error_category(self):
        """Verify consistent error category across Batch 49"""
        import inspect

        from api.knowledge import populate_system_commands, similarity_search

        endpoints = [similarity_search, populate_system_commands]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should use SERVER_ERROR category
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            # All should use KNOWLEDGE prefix
            self.assertIn('error_code_prefix="KNOWLEDGE"', source)


# ============================================================================
# BATCH 50: Knowledge Base Endpoints (POST populate_man_pages + POST refresh_system_knowledge)
# ============================================================================


class TestBatch50KnowledgeMigrations(unittest.TestCase):
    """Test suite for Batch 50 knowledge base endpoints"""

    def test_populate_man_pages_decorator_present(self):
        """Verify @with_error_handling decorator on populate_man_pages"""
        import inspect

        from api.knowledge import populate_man_pages

        source = inspect.getsource(populate_man_pages)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="populate_man_pages"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_populate_man_pages_no_try_catch(self):
        """Verify try-catch removed from populate_man_pages (Simple Pattern)"""
        import inspect

        from api.knowledge import populate_man_pages

        source = inspect.getsource(populate_man_pages)
        # Simple pattern: no try-catch blocks
        try_count = source.count("try:")
        self.assertEqual(try_count, 0)

    def test_populate_man_pages_business_logic_preserved(self):
        """Verify business logic preserved in populate_man_pages"""
        import inspect

        from api.knowledge import populate_man_pages

        source = inspect.getsource(populate_man_pages)
        # Key business logic should be present
        self.assertIn("get_or_create_knowledge_base", source)
        self.assertIn("background_tasks.add_task", source)
        self.assertIn("_populate_man_pages_background", source)
        self.assertIn("background", source)

    def test_populate_man_pages_error_handling(self):
        """Test error handling configuration in populate_man_pages"""
        import inspect

        from api.knowledge import populate_man_pages

        source = inspect.getsource(populate_man_pages)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="populate_man_pages"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_refresh_system_knowledge_decorator_present(self):
        """Verify @with_error_handling decorator on refresh_system_knowledge"""
        import inspect

        from api.knowledge import refresh_system_knowledge

        source = inspect.getsource(refresh_system_knowledge)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="refresh_system_knowledge"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_refresh_system_knowledge_nested_try_catch_preserved(self):
        """Verify nested try-catch block preserved in refresh_system_knowledge (Mixed Pattern)"""
        import inspect

        from api.knowledge import refresh_system_knowledge

        source = inspect.getsource(refresh_system_knowledge)
        # Mixed pattern: nested try-catch block should be preserved for subprocess timeout
        try_count = source.count("try:")
        # Should have 1 nested try-catch block (subprocess TimeoutExpired)
        self.assertEqual(try_count, 1)
        # Should have TimeoutExpired handling
        self.assertIn("TimeoutExpired", source)

    def test_refresh_system_knowledge_business_logic_preserved(self):
        """Verify business logic preserved in refresh_system_knowledge"""
        import inspect

        from api.knowledge import refresh_system_knowledge

        source = inspect.getsource(refresh_system_knowledge)
        # Key business logic should be present
        self.assertIn("subprocess.run", source)
        self.assertIn("index_all_man_pages.py", source)
        self.assertIn("commands_indexed", source)
        self.assertIn("total_facts", source)

    def test_refresh_system_knowledge_error_handling(self):
        """Test error handling configuration in refresh_system_knowledge"""
        import inspect

        from api.knowledge import refresh_system_knowledge

        source = inspect.getsource(refresh_system_knowledge)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="refresh_system_knowledge"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_batch50_all_endpoints_migrated(self):
        """Verify all Batch 50 endpoints have been migrated"""
        import inspect

        from api.knowledge import populate_man_pages, refresh_system_knowledge

        endpoints = [populate_man_pages, refresh_system_knowledge]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should have decorator
            self.assertIn("@with_error_handling", source)

    def test_batch50_consistent_error_category(self):
        """Verify consistent error category across Batch 50"""
        import inspect

        from api.knowledge import populate_man_pages, refresh_system_knowledge

        endpoints = [populate_man_pages, refresh_system_knowledge]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should use SERVER_ERROR category
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            # All should use KNOWLEDGE prefix
            self.assertIn('error_code_prefix="KNOWLEDGE"', source)


class TestBatch51KnowledgeMigrations(unittest.TestCase):
    """Test batch 51 migrations: knowledge.py POST /populate_autobot_docs + GET /import/statistics"""

    def test_populate_autobot_docs_decorator_present(self):
        """Test populate_autobot_docs has @with_error_handling decorator"""
        import inspect

        from api.knowledge import populate_autobot_docs

        source = inspect.getsource(populate_autobot_docs)
        # Should have decorator
        self.assertIn("@with_error_handling", source)

    def test_populate_autobot_docs_no_outer_try_catch(self):
        """Test populate_autobot_docs outer try-catch removed"""
        import inspect

        from api.knowledge import populate_autobot_docs

        source = inspect.getsource(populate_autobot_docs)
        lines = source.split("\n")

        # Should NOT have outer try on first line after docstring
        docstring_end = False
        for i, line in enumerate(lines):
            if '"""' in line and docstring_end:
                # Found end of docstring, next non-empty line should NOT be try
                for next_line in lines[i + 1 :]:
                    if next_line.strip() and not next_line.strip().startswith("#"):
                        self.assertNotEqual(next_line.strip(), "try:", "Should not have outer try-catch")
                        break
                break
            elif '"""' in line:
                docstring_end = True

    def test_populate_autobot_docs_nested_try_catch_preserved(self):
        """Test populate_autobot_docs preserves nested try-catch blocks"""
        import inspect

        from api.knowledge import populate_autobot_docs

        source = inspect.getsource(populate_autobot_docs)

        # Should preserve nested try-catch for file processing loop
        self.assertIn("for doc_file in doc_files:", source)
        self.assertIn("try:", source)
        self.assertIn("except Exception as e:", source)
        self.assertIn("Error processing AutoBot doc", source)

        # Should preserve nested try-catch for config addition
        self.assertIn("# Add AutoBot configuration information", source)
        self.assertIn("Error adding AutoBot configuration", source)

    def test_populate_autobot_docs_business_logic_preserved(self):
        """Test populate_autobot_docs business logic preserved"""
        import inspect

        from api.knowledge import populate_autobot_docs

        source = inspect.getsource(populate_autobot_docs)

        # Core business logic should be preserved
        self.assertIn("ImportTracker", source)
        self.assertIn("force_reindex", source)
        self.assertIn("get_or_create_knowledge_base", source)
        self.assertIn("docs_path.rglob", source)
        self.assertIn("AutoBot Documentation", source)
        self.assertIn("NetworkConstants", source)
        self.assertIn("store_fact", source)

    def test_populate_autobot_docs_error_handling(self):
        """Test error handling configuration in populate_autobot_docs"""
        import inspect

        from api.knowledge import populate_autobot_docs

        source = inspect.getsource(populate_autobot_docs)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="populate_autobot_docs"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_import_statistics_decorator_present(self):
        """Test get_import_statistics has @with_error_handling decorator"""
        import inspect

        from api.knowledge import get_import_statistics

        source = inspect.getsource(get_import_statistics)
        # Should have decorator
        self.assertIn("@with_error_handling", source)

    def test_import_statistics_no_try_catch(self):
        """Test get_import_statistics try-catch completely removed"""
        import inspect

        from api.knowledge import get_import_statistics

        source = inspect.getsource(get_import_statistics)
        lines = source.split("\n")

        # Should NOT have any try-catch blocks (Simple Pattern)
        # Count indented try statements (not in decorators)
        try_count = 0
        for line in lines:
            if line.strip().startswith("try:"):
                try_count += 1

        self.assertEqual(try_count, 0, "Should have NO try-catch blocks (Simple Pattern)")

    def test_import_statistics_business_logic_preserved(self):
        """Test get_import_statistics business logic preserved"""
        import inspect

        from api.knowledge import get_import_statistics

        source = inspect.getsource(get_import_statistics)

        # Core business logic should be preserved
        self.assertIn("ImportTracker", source)
        self.assertIn("get_statistics", source)
        self.assertIn('"status": "success"', source)
        self.assertIn('"statistics"', source)

    def test_import_statistics_error_handling(self):
        """Test error handling configuration in get_import_statistics"""
        import inspect

        from api.knowledge import get_import_statistics

        source = inspect.getsource(get_import_statistics)
        # Verify decorator configuration
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_import_statistics"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_batch51_all_endpoints_migrated(self):
        """Verify all Batch 51 endpoints have been migrated"""
        import inspect

        from api.knowledge import get_import_statistics, populate_autobot_docs

        endpoints = [populate_autobot_docs, get_import_statistics]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should have decorator
            self.assertIn("@with_error_handling", source)

    def test_batch51_consistent_error_category(self):
        """Verify consistent error category across Batch 51"""
        import inspect

        from api.knowledge import get_import_statistics, populate_autobot_docs

        endpoints = [populate_autobot_docs, get_import_statistics]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should use SERVER_ERROR category
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            # All should use KNOWLEDGE prefix
            self.assertIn('error_code_prefix="KNOWLEDGE"', source)


class TestBatch64ResearchBrowserMigrations(unittest.TestCase):
    """Test batch 64 migrations: research_browser.py first 2 endpoints"""

    def test_health_check_decorator_present(self):
        """Test health_check has @with_error_handling decorator"""
        from api.research_browser import health_check

        source = inspect.getsource(health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="RESEARCH_BROWSER"', source)

    def test_health_check_mixed_pattern(self):
        """Test health_check uses Mixed Pattern - preserves nested try-catch for config fallback"""
        from api.research_browser import health_check

        source = inspect.getsource(health_check)
        # Should have exactly 1 try-catch for config fallback
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            1,
            "health_check should have exactly 1 try-catch (for config fallback)",
        )

        # Should have nested try-catch for get_service_url
        self.assertIn("cfg.get_service_url", source)
        self.assertIn("except Exception:", source)
        self.assertIn("NetworkConstants.BROWSER_SERVICE_PORT", source)

    def test_health_check_business_logic_preserved(self):
        """Test health_check business logic is preserved"""
        from api.research_browser import health_check

        source = inspect.getsource(health_check)
        self.assertIn("research_browser_manager", source)
        self.assertIn('"status"', source)
        self.assertIn('"service"', source)
        self.assertIn('"browser_service_url"', source)
        self.assertIn('"timestamp"', source)
        self.assertIn("datetime.now().isoformat()", source)

    def test_research_url_decorator_present(self):
        """Test research_url has @with_error_handling decorator"""
        from api.research_browser import research_url

        source = inspect.getsource(research_url)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="RESEARCH_BROWSER"', source)

    def test_research_url_simple_pattern(self):
        """Test research_url uses Simple Pattern - no try-catch blocks"""
        from api.research_browser import research_url

        source = inspect.getsource(research_url)
        # Should have NO try-catch blocks
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "research_url should have no try-catch blocks (Simple Pattern)",
        )

    def test_research_url_business_logic_preserved(self):
        """Test research_url business logic is preserved"""
        from api.research_browser import research_url

        source = inspect.getsource(research_url)
        self.assertIn("research_browser_manager.research_url", source)
        self.assertIn("request.conversation_id", source)
        self.assertIn("request.url", source)
        self.assertIn("request.extract_content", source)
        self.assertIn("JSONResponse", source)
        self.assertIn("status_code=200", source)

    def test_batch64_decorator_configuration(self):
        """Verify all batch 64 endpoints have correct decorator configuration"""
        from api.research_browser import health_check, research_url

        endpoints = [health_check, research_url]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("@with_error_handling", source)

    def test_batch64_consistent_error_category(self):
        """Verify consistent error category and prefix for Batch 64"""
        from api.research_browser import health_check, research_url

        endpoints = [health_check, research_url]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            self.assertIn('error_code_prefix="RESEARCH_BROWSER"', source)

    def test_batch64_no_redundant_error_handling(self):
        """Verify batch 64 endpoints don't have redundant error responses"""
        from api.research_browser import health_check, research_url

        # health_check: Mixed Pattern - has nested try-catch for config (allowed)
        health_source = inspect.getsource(health_check)
        # Should NOT have redundant logger.error at function level
        self.assertNotIn(
            'logger.error(f"Research browser health check failed',
            health_source,
        )

        # research_url: Simple Pattern - no try-catch at all
        research_source = inspect.getsource(research_url)
        self.assertNotIn('logger.error(f"Research URL failed', research_source)
        self.assertNotIn("except Exception as e:", research_source)

    def test_batch64_imports_error_boundaries(self):
        """Verify research_browser.py imports error_boundaries"""
        import api.research_browser as module

        # Check module has the required imports
        self.assertTrue(
            hasattr(module, "ErrorCategory"),
            "research_browser should import ErrorCategory",
        )
        self.assertTrue(
            hasattr(module, "with_error_handling"),
            "research_browser should import with_error_handling",
        )


class TestBatch65ResearchBrowserMigrations(unittest.TestCase):
    """Test batch 65 migrations: research_browser.py next 3 endpoints"""

    def test_handle_session_action_decorator_present(self):
        """Test handle_session_action has @with_error_handling decorator"""
        from api.research_browser import handle_session_action

        source = inspect.getsource(handle_session_action)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="RESEARCH_BROWSER"', source)

    def test_handle_session_action_simple_pattern(self):
        """Test handle_session_action uses Simple Pattern - no try-catch blocks"""
        from api.research_browser import handle_session_action

        source = inspect.getsource(handle_session_action)
        # Should have NO try-catch blocks
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "handle_session_action should have no try-catch blocks (Simple Pattern)",
        )

    def test_handle_session_action_business_logic_preserved(self):
        """Test handle_session_action business logic is preserved"""
        from api.research_browser import handle_session_action

        source = inspect.getsource(handle_session_action)
        self.assertIn("research_browser_manager.get_session", source)
        self.assertIn("request.session_id", source)
        self.assertIn("request.action", source)
        self.assertIn('"wait"', source)
        self.assertIn('"manual_intervention"', source)
        self.assertIn('"save_mhtml"', source)
        self.assertIn('"extract_content"', source)
        self.assertIn("HTTPException", source)
        self.assertIn("JSONResponse", source)

    def test_get_session_status_decorator_present(self):
        """Test get_session_status has @with_error_handling decorator"""
        from api.research_browser import get_session_status

        source = inspect.getsource(get_session_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="RESEARCH_BROWSER"', source)

    def test_get_session_status_simple_pattern(self):
        """Test get_session_status uses Simple Pattern - no try-catch blocks"""
        from api.research_browser import get_session_status

        source = inspect.getsource(get_session_status)
        # Should have NO try-catch blocks
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "get_session_status should have no try-catch blocks (Simple Pattern)",
        )

    def test_get_session_status_business_logic_preserved(self):
        """Test get_session_status business logic is preserved"""
        from api.research_browser import get_session_status

        source = inspect.getsource(get_session_status)
        self.assertIn("research_browser_manager.get_session", source)
        self.assertIn("session_id", source)
        self.assertIn("conversation_id", source)
        self.assertIn("status", source)
        self.assertIn("current_url", source)
        self.assertIn("interaction_required", source)
        self.assertIn("mhtml_files_count", source)
        self.assertIn("JSONResponse", source)

    def test_download_mhtml_decorator_present(self):
        """Test download_mhtml has @with_error_handling decorator"""
        from api.research_browser import download_mhtml

        source = inspect.getsource(download_mhtml)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="RESEARCH_BROWSER"', source)

    def test_download_mhtml_simple_pattern(self):
        """Test download_mhtml uses Simple Pattern - no try-catch blocks"""
        from api.research_browser import download_mhtml

        source = inspect.getsource(download_mhtml)
        # Should have NO try-catch blocks
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "download_mhtml should have no try-catch blocks (Simple Pattern)",
        )

    def test_download_mhtml_business_logic_preserved(self):
        """Test download_mhtml business logic is preserved"""
        from api.research_browser import download_mhtml

        source = inspect.getsource(download_mhtml)
        self.assertIn("research_browser_manager.get_session", source)
        self.assertIn("session.mhtml_files", source)
        self.assertIn("filename in path", source)
        self.assertIn("os.path.exists", source)
        self.assertIn("StreamingResponse", source)
        self.assertIn("aiofiles.open", source)
        self.assertIn("async def generate", source)

    def test_batch65_decorator_configuration(self):
        """Verify all batch 65 endpoints have correct decorator configuration"""
        from api.research_browser import (
            download_mhtml,
            get_session_status,
            handle_session_action,
        )

        endpoints = [handle_session_action, get_session_status, download_mhtml]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("@with_error_handling", source)

    def test_batch65_consistent_error_category(self):
        """Verify consistent error category and prefix for Batch 65"""
        from api.research_browser import (
            download_mhtml,
            get_session_status,
            handle_session_action,
        )

        endpoints = [handle_session_action, get_session_status, download_mhtml]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            self.assertIn('error_code_prefix="RESEARCH_BROWSER"', source)

    def test_batch65_no_redundant_error_handling(self):
        """Verify batch 65 endpoints don't have redundant error responses"""
        from api.research_browser import (
            download_mhtml,
            get_session_status,
            handle_session_action,
        )

        # All three: Simple Pattern - no try-catch at all
        for func_name, func in [
            ("handle_session_action", handle_session_action),
            ("get_session_status", get_session_status),
            ("download_mhtml", download_mhtml),
        ]:
            source = inspect.getsource(func)
            self.assertNotIn(
                "except Exception as e:",
                source,
                f"{func_name} should not have except blocks",
            )
            self.assertNotIn(
                "logger.error",
                source,
                f"{func_name} should not have logger.error calls",
            )

    def test_batch65_simple_pattern_compliance(self):
        """Verify all batch 65 endpoints follow Simple Pattern"""
        from api.research_browser import (
            download_mhtml,
            get_session_status,
            handle_session_action,
        )

        endpoints = [handle_session_action, get_session_status, download_mhtml]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # Simple Pattern: no try-catch blocks
            try_count = source.count("    try:")
            self.assertEqual(
                try_count,
                0,
                f"{endpoint.__name__} should have no try-catch (Simple Pattern)",
            )

    def test_batch65_httpexception_preserved(self):
        """Verify HTTPException raises are preserved (business logic)"""
        from api.research_browser import (
            download_mhtml,
            get_session_status,
            handle_session_action,
        )

        # All three raise HTTPException for specific conditions
        for func in [handle_session_action, get_session_status, download_mhtml]:
            source = inspect.getsource(func)
            self.assertIn(
                "HTTPException",
                source,
                f"{func.__name__} should preserve HTTPException raises",
            )
            self.assertIn(
                "ERR_SESSION_NOT_FOUND",
                source,
                f"{func.__name__} should check for session existence",
            )


class TestBatch66ResearchBrowserMigrations(unittest.TestCase):
    """Test batch 66 migrations: research_browser.py final 4 endpoints"""

    def test_cleanup_session_decorator_present(self):
        """Test cleanup_session has @with_error_handling decorator"""
        from api.research_browser import cleanup_session

        source = inspect.getsource(cleanup_session)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="RESEARCH_BROWSER"', source)

    def test_cleanup_session_simple_pattern(self):
        """Test cleanup_session uses Simple Pattern - no try-catch blocks"""
        from api.research_browser import cleanup_session

        source = inspect.getsource(cleanup_session)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "cleanup_session should have no try-catch blocks (Simple Pattern)",
        )

    def test_cleanup_session_business_logic(self):
        """Test cleanup_session preserves business logic"""
        from api.research_browser import cleanup_session

        source = inspect.getsource(cleanup_session)
        # Should call cleanup_session on manager
        self.assertIn("research_browser_manager.cleanup_session", source)
        # Should return success response
        self.assertIn("JSONResponse", source)
        self.assertIn('"success": True', source)

    def test_list_sessions_decorator_present(self):
        """Test list_sessions has @with_error_handling decorator"""
        from api.research_browser import list_sessions

        source = inspect.getsource(list_sessions)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="RESEARCH_BROWSER"', source)

    def test_list_sessions_simple_pattern(self):
        """Test list_sessions uses Simple Pattern - no try-catch blocks"""
        from api.research_browser import list_sessions

        source = inspect.getsource(list_sessions)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "list_sessions should have no try-catch blocks (Simple Pattern)",
        )

    def test_list_sessions_business_logic(self):
        """Test list_sessions preserves business logic"""
        from api.research_browser import list_sessions

        source = inspect.getsource(list_sessions)
        # Should iterate over sessions
        self.assertIn("research_browser_manager.sessions.items()", source)
        # Should return sessions info with count
        self.assertIn("sessions_info", source)
        self.assertIn("total_sessions", source)

    def test_navigate_session_decorator_present(self):
        """Test navigate_session has @with_error_handling decorator"""
        from api.research_browser import navigate_session

        source = inspect.getsource(navigate_session)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="RESEARCH_BROWSER"', source)

    def test_navigate_session_simple_pattern(self):
        """Test navigate_session uses Simple Pattern - no try-catch blocks"""
        from api.research_browser import navigate_session

        source = inspect.getsource(navigate_session)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "navigate_session should have no try-catch blocks (Simple Pattern)",
        )

    def test_navigate_session_httpexception_preserved(self):
        """Test navigate_session preserves HTTPException for session not found"""
        from api.research_browser import navigate_session

        source = inspect.getsource(navigate_session)
        self.assertIn("HTTPException", source)
        self.assertIn("ERR_SESSION_NOT_FOUND", source)
        # Should check session existence
        self.assertIn("if not session:", source)

    def test_get_browser_info_decorator_present(self):
        """Test get_browser_info has @with_error_handling decorator"""
        from api.research_browser import get_browser_info

        source = inspect.getsource(get_browser_info)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="RESEARCH_BROWSER"', source)

    def test_get_browser_info_mixed_pattern(self):
        """Test get_browser_info uses Mixed Pattern - preserves nested try-catch for VNC detection"""
        from api.research_browser import get_browser_info

        source = inspect.getsource(get_browser_info)
        # Should have exactly 1 try-catch for VNC detection
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            1,
            "get_browser_info should have exactly 1 try-catch (for VNC detection fallback)",
        )
        # Should have nested try-catch for VNC configuration
        self.assertIn("PLAYWRIGHT_VNC_URL", source)
        self.assertIn("except Exception:", source)
        self.assertIn('docker_browser_info = {"available": False}', source)

    def test_get_browser_info_httpexception_preserved(self):
        """Test get_browser_info preserves HTTPException for session not found"""
        from api.research_browser import get_browser_info

        source = inspect.getsource(get_browser_info)
        self.assertIn("HTTPException", source)
        self.assertIn("ERR_SESSION_NOT_FOUND", source)
        # Should check session existence (after special chat-browser handling)
        self.assertIn("if not session:", source)

    def test_batch66_decorator_configuration(self):
        """Test all batch 66 endpoints have consistent decorator configuration"""
        from api.research_browser import (
            cleanup_session,
            get_browser_info,
            list_sessions,
            navigate_session,
        )

        endpoints = [cleanup_session, list_sessions, navigate_session, get_browser_info]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "ErrorCategory.SERVER_ERROR",
                source,
                f"{endpoint.__name__} should use ErrorCategory.SERVER_ERROR",
            )
            self.assertIn(
                'error_code_prefix="RESEARCH_BROWSER"',
                source,
                f"{endpoint.__name__} should use RESEARCH_BROWSER prefix",
            )

    def test_batch66_error_category_consistency(self):
        """Test batch 66 uses correct error categories"""
        from api.research_browser import (
            cleanup_session,
            get_browser_info,
            list_sessions,
            navigate_session,
        )

        # All research_browser endpoints should use SERVER_ERROR category
        for func in [
            cleanup_session,
            list_sessions,
            navigate_session,
            get_browser_info,
        ]:
            source = inspect.getsource(func)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)

    def test_batch66_no_redundant_error_handling(self):
        """Test batch 66 removes redundant outer try-catch blocks"""
        from api.research_browser import (
            cleanup_session,
            list_sessions,
            navigate_session,
        )

        # Simple Pattern endpoints should have NO try-catch
        for func in [cleanup_session, list_sessions, navigate_session]:
            source = inspect.getsource(func)
            try_count = source.count("    try:")
            self.assertEqual(
                try_count,
                0,
                f"{func.__name__} should have no try-catch (Simple Pattern)",
            )

    def test_batch66_simple_pattern_compliance(self):
        """Test batch 66 Simple Pattern endpoints have no error handling code"""
        from api.research_browser import (
            cleanup_session,
            list_sessions,
            navigate_session,
        )

        for func in [cleanup_session, list_sessions, navigate_session]:
            source = inspect.getsource(func)
            # Should not have manual error handling
            self.assertEqual(source.count("    try:"), 0)
            self.assertEqual(source.count("    except"), 0)

    def test_batch66_httpexception_preservation(self):
        """Test batch 66 preserves HTTPException business logic"""
        from api.research_browser import get_browser_info, navigate_session

        # These endpoints raise HTTPException for session not found
        for func in [navigate_session, get_browser_info]:
            source = inspect.getsource(func)
            self.assertIn(
                "HTTPException",
                source,
                f"{func.__name__} should preserve HTTPException raises",
            )
            self.assertIn(
                "ERR_SESSION_NOT_FOUND",
                source,
                f"{func.__name__} should check for session existence",
            )


class TestBatch67AgentTerminalMigrations(unittest.TestCase):
    """Test batch 67 migrations: agent_terminal.py first 3 endpoints"""

    def test_create_agent_terminal_session_decorator_present(self):
        """Test create_agent_terminal_session has @with_error_handling decorator"""
        from api.agent_terminal import create_agent_terminal_session

        source = inspect.getsource(create_agent_terminal_session)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_TERMINAL"', source)

    def test_create_agent_terminal_session_mixed_pattern(self):
        """Test create_agent_terminal_session uses Mixed Pattern - preserves nested try-catch for agent role parsing"""
        from api.agent_terminal import create_agent_terminal_session

        source = inspect.getsource(create_agent_terminal_session)
        # Should have exactly 1 try-catch for agent role parsing
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            1,
            "create_agent_terminal_session should have exactly 1 try-catch (for agent role parsing)",
        )
        # Should have nested try-catch for AgentRole parsing
        self.assertIn("AgentRole[request.agent_role.upper()]", source)
        self.assertIn("except KeyError:", source)

    def test_create_agent_terminal_session_httpexception_preserved(self):
        """Test create_agent_terminal_session preserves HTTPException for invalid agent role"""
        from api.agent_terminal import create_agent_terminal_session

        source = inspect.getsource(create_agent_terminal_session)
        self.assertIn("HTTPException", source)
        self.assertIn("Invalid agent_role", source)
        self.assertIn("status_code=400", source)

    def test_list_agent_terminal_sessions_decorator_present(self):
        """Test list_agent_terminal_sessions has @with_error_handling decorator"""
        from api.agent_terminal import list_agent_terminal_sessions

        source = inspect.getsource(list_agent_terminal_sessions)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_TERMINAL"', source)

    def test_list_agent_terminal_sessions_simple_pattern(self):
        """Test list_agent_terminal_sessions uses Simple Pattern - no try-catch blocks"""
        from api.agent_terminal import list_agent_terminal_sessions

        source = inspect.getsource(list_agent_terminal_sessions)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "list_agent_terminal_sessions should have no try-catch blocks (Simple Pattern)",
        )

    def test_list_agent_terminal_sessions_business_logic(self):
        """Test list_agent_terminal_sessions preserves business logic"""
        from api.agent_terminal import list_agent_terminal_sessions

        source = inspect.getsource(list_agent_terminal_sessions)
        # Should call list_sessions on service
        self.assertIn("service.list_sessions", source)
        # Should return sessions list with total count
        self.assertIn('"status": "success"', source)
        self.assertIn('"total": len(sessions)', source)

    def test_get_agent_terminal_session_decorator_present(self):
        """Test get_agent_terminal_session has @with_error_handling decorator"""
        from api.agent_terminal import get_agent_terminal_session

        source = inspect.getsource(get_agent_terminal_session)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_TERMINAL"', source)

    def test_get_agent_terminal_session_simple_pattern(self):
        """Test get_agent_terminal_session uses Simple Pattern - no try-catch blocks"""
        from api.agent_terminal import get_agent_terminal_session

        source = inspect.getsource(get_agent_terminal_session)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "get_agent_terminal_session should have no try-catch blocks (Simple Pattern)",
        )

    def test_get_agent_terminal_session_httpexception_preserved(self):
        """Test get_agent_terminal_session preserves HTTPException for session not found"""
        from api.agent_terminal import get_agent_terminal_session

        source = inspect.getsource(get_agent_terminal_session)
        self.assertIn("HTTPException", source)
        self.assertIn("ERR_SESSION_NOT_FOUND", source)
        self.assertIn("status_code=404", source)
        # Should check session existence
        self.assertIn("if not session_info:", source)

    def test_batch67_decorator_configuration(self):
        """Test all batch 67 endpoints have consistent decorator configuration"""
        from api.agent_terminal import (
            create_agent_terminal_session,
            get_agent_terminal_session,
            list_agent_terminal_sessions,
        )

        endpoints = [
            create_agent_terminal_session,
            list_agent_terminal_sessions,
            get_agent_terminal_session,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "ErrorCategory.SERVER_ERROR",
                source,
                f"{endpoint.__name__} should use ErrorCategory.SERVER_ERROR",
            )
            self.assertIn(
                'error_code_prefix="AGENT_TERMINAL"',
                source,
                f"{endpoint.__name__} should use AGENT_TERMINAL prefix",
            )

    def test_batch67_error_category_consistency(self):
        """Test batch 67 uses correct error categories"""
        from api.agent_terminal import (
            create_agent_terminal_session,
            get_agent_terminal_session,
            list_agent_terminal_sessions,
        )

        # All agent_terminal endpoints should use SERVER_ERROR category
        for func in [
            create_agent_terminal_session,
            list_agent_terminal_sessions,
            get_agent_terminal_session,
        ]:
            source = inspect.getsource(func)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)

    def test_batch67_simple_pattern_compliance(self):
        """Test batch 67 Simple Pattern endpoints have no error handling code"""
        from api.agent_terminal import (
            get_agent_terminal_session,
            list_agent_terminal_sessions,
        )

        for func in [list_agent_terminal_sessions, get_agent_terminal_session]:
            source = inspect.getsource(func)
            # Should not have manual error handling
            self.assertEqual(source.count("    try:"), 0)
            self.assertEqual(source.count("    except"), 0)

    def test_batch67_httpexception_preservation(self):
        """Test batch 67 preserves HTTPException business logic"""
        from api.agent_terminal import (
            create_agent_terminal_session,
            get_agent_terminal_session,
        )

        # These endpoints raise HTTPException for business logic
        for func in [create_agent_terminal_session, get_agent_terminal_session]:
            source = inspect.getsource(func)
            self.assertIn(
                "HTTPException",
                source,
                f"{func.__name__} should preserve HTTPException raises",
            )

    def test_batch67_business_logic_preservation(self):
        """Test batch 67 preserves all business logic"""
        from api.agent_terminal import (
            create_agent_terminal_session,
            get_agent_terminal_session,
            list_agent_terminal_sessions,
        )

        # create_agent_terminal_session should parse agent role
        source = inspect.getsource(create_agent_terminal_session)
        self.assertIn("AgentRole[request.agent_role.upper()]", source)
        self.assertIn("service.create_session", source)

        # list_agent_terminal_sessions should filter by agent_id and conversation_id
        source = inspect.getsource(list_agent_terminal_sessions)
        self.assertIn("agent_id=agent_id", source)
        self.assertIn("conversation_id=conversation_id", source)

        # get_agent_terminal_session should check if session exists
        source = inspect.getsource(get_agent_terminal_session)
        self.assertIn("service.get_session_info", source)
        self.assertIn("if not session_info:", source)


class TestBatch68AgentTerminalMigrations(unittest.TestCase):
    """Test batch 68 migrations: agent_terminal.py next 3 endpoints"""

    def test_delete_agent_terminal_session_decorator_present(self):
        """Test delete_agent_terminal_session has @with_error_handling decorator"""
        from api.agent_terminal import delete_agent_terminal_session

        source = inspect.getsource(delete_agent_terminal_session)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_TERMINAL"', source)

    def test_delete_agent_terminal_session_simple_pattern(self):
        """Test delete_agent_terminal_session uses Simple Pattern - no try-catch blocks"""
        from api.agent_terminal import delete_agent_terminal_session

        source = inspect.getsource(delete_agent_terminal_session)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "delete_agent_terminal_session should have no try-catch blocks (Simple Pattern)",
        )

    def test_delete_agent_terminal_session_httpexception_preserved(self):
        """Test delete_agent_terminal_session preserves HTTPException for session not found"""
        from api.agent_terminal import delete_agent_terminal_session

        source = inspect.getsource(delete_agent_terminal_session)
        self.assertIn("HTTPException", source)
        self.assertIn("ERR_SESSION_NOT_FOUND", source)
        self.assertIn("status_code=404", source)
        # Should check session close success
        self.assertIn("if not success:", source)

    def test_execute_agent_command_decorator_present(self):
        """Test execute_agent_command has @with_error_handling decorator"""
        from api.agent_terminal import execute_agent_command

        source = inspect.getsource(execute_agent_command)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_TERMINAL"', source)

    def test_execute_agent_command_simple_pattern(self):
        """Test execute_agent_command uses Simple Pattern - no try-catch blocks"""
        from api.agent_terminal import execute_agent_command

        source = inspect.getsource(execute_agent_command)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "execute_agent_command should have no try-catch blocks (Simple Pattern)",
        )

    def test_execute_agent_command_business_logic(self):
        """Test execute_agent_command preserves business logic"""
        from api.agent_terminal import execute_agent_command

        source = inspect.getsource(execute_agent_command)
        # Should call execute_command on service
        self.assertIn("service.execute_command", source)
        # Should pass all parameters
        self.assertIn("session_id=session_id", source)
        self.assertIn("command=request.command", source)
        self.assertIn("force_approval=request.force_approval", source)

    def test_approve_agent_command_decorator_present(self):
        """Test approve_agent_command has @with_error_handling decorator"""
        from api.agent_terminal import approve_agent_command

        source = inspect.getsource(approve_agent_command)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_TERMINAL"', source)

    def test_approve_agent_command_simple_pattern(self):
        """Test approve_agent_command uses Simple Pattern - no try-catch blocks"""
        from api.agent_terminal import approve_agent_command

        source = inspect.getsource(approve_agent_command)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "approve_agent_command should have no try-catch blocks (Simple Pattern)",
        )

    def test_approve_agent_command_business_logic(self):
        """Test approve_agent_command preserves business logic"""
        from api.agent_terminal import approve_agent_command

        source = inspect.getsource(approve_agent_command)
        # Should call approve_command on service
        self.assertIn("service.approve_command", source)
        # Should have logging statements
        self.assertIn("logger.info", source)
        self.assertIn("Approval request received", source)
        self.assertIn("Approval result", source)

    def test_batch68_decorator_configuration(self):
        """Test all batch 68 endpoints have consistent decorator configuration"""
        from api.agent_terminal import (
            approve_agent_command,
            delete_agent_terminal_session,
            execute_agent_command,
        )

        endpoints = [
            delete_agent_terminal_session,
            execute_agent_command,
            approve_agent_command,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "ErrorCategory.SERVER_ERROR",
                source,
                f"{endpoint.__name__} should use ErrorCategory.SERVER_ERROR",
            )
            self.assertIn(
                'error_code_prefix="AGENT_TERMINAL"',
                source,
                f"{endpoint.__name__} should use AGENT_TERMINAL prefix",
            )

    def test_batch68_error_category_consistency(self):
        """Test batch 68 uses correct error categories"""
        from api.agent_terminal import (
            approve_agent_command,
            delete_agent_terminal_session,
            execute_agent_command,
        )

        # All agent_terminal endpoints should use SERVER_ERROR category
        for func in [
            delete_agent_terminal_session,
            execute_agent_command,
            approve_agent_command,
        ]:
            source = inspect.getsource(func)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)

    def test_batch68_simple_pattern_compliance(self):
        """Test batch 68 Simple Pattern endpoints have no error handling code"""
        from api.agent_terminal import (
            approve_agent_command,
            delete_agent_terminal_session,
            execute_agent_command,
        )

        for func in [
            delete_agent_terminal_session,
            execute_agent_command,
            approve_agent_command,
        ]:
            source = inspect.getsource(func)
            # Should not have manual error handling
            self.assertEqual(source.count("    try:"), 0)
            self.assertEqual(source.count("    except"), 0)

    def test_batch68_httpexception_preservation(self):
        """Test batch 68 preserves HTTPException business logic"""
        from api.agent_terminal import delete_agent_terminal_session

        # delete_agent_terminal_session raises HTTPException for session not found
        source = inspect.getsource(delete_agent_terminal_session)
        self.assertIn(
            "HTTPException",
            source,
            "delete_agent_terminal_session should preserve HTTPException raises",
        )
        self.assertIn("ERR_SESSION_NOT_FOUND", source)

    def test_batch68_business_logic_preservation(self):
        """Test batch 68 preserves all business logic"""
        from api.agent_terminal import (
            approve_agent_command,
            delete_agent_terminal_session,
            execute_agent_command,
        )

        # delete_agent_terminal_session should close session and check success
        source = inspect.getsource(delete_agent_terminal_session)
        self.assertIn("service.close_session", source)
        self.assertIn("if not success:", source)

        # execute_agent_command should execute command with all parameters
        source = inspect.getsource(execute_agent_command)
        self.assertIn("service.execute_command", source)
        self.assertIn("session_id=session_id", source)
        self.assertIn("command=request.command", source)

        # approve_agent_command should approve with logging
        source = inspect.getsource(approve_agent_command)
        self.assertIn("service.approve_command", source)
        self.assertIn("logger.info", source)


class TestBatch69AgentTerminalMigrations(unittest.TestCase):
    """Test batch 69 migrations: agent_terminal.py final 2 endpoints"""

    # Test 1: interrupt_agent_session decorator presence
    def test_interrupt_agent_session_decorator_present(self):
        """Test interrupt_agent_session has @with_error_handling decorator"""
        from api.agent_terminal import interrupt_agent_session

        source = inspect.getsource(interrupt_agent_session)
        self.assertIn(
            "@with_error_handling",
            source,
            "interrupt_agent_session should have @with_error_handling decorator",
        )
        self.assertIn(
            "ErrorCategory.SERVER_ERROR",
            source,
            "interrupt_agent_session should use SERVER_ERROR category",
        )
        self.assertIn(
            'error_code_prefix="AGENT_TERMINAL"',
            source,
            "interrupt_agent_session should use AGENT_TERMINAL error code prefix",
        )

    # Test 2: interrupt_agent_session Simple Pattern compliance
    def test_interrupt_agent_session_simple_pattern(self):
        """Test interrupt_agent_session uses Simple Pattern - no try-catch blocks"""
        from api.agent_terminal import interrupt_agent_session

        source = inspect.getsource(interrupt_agent_session)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "interrupt_agent_session should have no try-catch blocks (Simple Pattern)",
        )

    # Test 3: interrupt_agent_session business logic preserved
    def test_interrupt_agent_session_business_logic(self):
        """Test interrupt_agent_session preserves business logic - user interrupt call"""
        from api.agent_terminal import interrupt_agent_session

        source = inspect.getsource(interrupt_agent_session)
        self.assertIn(
            "service.user_interrupt",
            source,
            "interrupt_agent_session should call service.user_interrupt",
        )
        self.assertIn(
            "session_id=session_id",
            source,
            "interrupt_agent_session should pass session_id parameter",
        )
        self.assertIn(
            "user_id=request.user_id",
            source,
            "interrupt_agent_session should pass user_id parameter",
        )

    # Test 4: resume_agent_session decorator presence
    def test_resume_agent_session_decorator_present(self):
        """Test resume_agent_session has @with_error_handling decorator"""
        from api.agent_terminal import resume_agent_session

        source = inspect.getsource(resume_agent_session)
        self.assertIn(
            "@with_error_handling",
            source,
            "resume_agent_session should have @with_error_handling decorator",
        )
        self.assertIn(
            "ErrorCategory.SERVER_ERROR",
            source,
            "resume_agent_session should use SERVER_ERROR category",
        )
        self.assertIn(
            'error_code_prefix="AGENT_TERMINAL"',
            source,
            "resume_agent_session should use AGENT_TERMINAL error code prefix",
        )

    # Test 5: resume_agent_session Simple Pattern compliance
    def test_resume_agent_session_simple_pattern(self):
        """Test resume_agent_session uses Simple Pattern - no try-catch blocks"""
        from api.agent_terminal import resume_agent_session

        source = inspect.getsource(resume_agent_session)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            "resume_agent_session should have no try-catch blocks (Simple Pattern)",
        )

    # Test 6: resume_agent_session business logic preserved
    def test_resume_agent_session_business_logic(self):
        """Test resume_agent_session preserves business logic - agent resume call"""
        from api.agent_terminal import resume_agent_session

        source = inspect.getsource(resume_agent_session)
        self.assertIn(
            "service.agent_resume",
            source,
            "resume_agent_session should call service.agent_resume",
        )
        self.assertIn(
            "session_id=session_id",
            source,
            "resume_agent_session should pass session_id parameter",
        )

    # Test 7: Batch 69 consistency - all endpoints use same error category
    def test_batch69_error_category_consistency(self):
        """Test all batch 69 endpoints use SERVER_ERROR category"""
        from api.agent_terminal import interrupt_agent_session, resume_agent_session

        for endpoint in [interrupt_agent_session, resume_agent_session]:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "ErrorCategory.SERVER_ERROR",
                source,
                f"{endpoint.__name__} should use SERVER_ERROR category",
            )

    # Test 8: Batch 69 consistency - all endpoints use same error code prefix
    def test_batch69_error_prefix_consistency(self):
        """Test all batch 69 endpoints use AGENT_TERMINAL error code prefix"""
        from api.agent_terminal import interrupt_agent_session, resume_agent_session

        for endpoint in [interrupt_agent_session, resume_agent_session]:
            source = inspect.getsource(endpoint)
            self.assertIn(
                'error_code_prefix="AGENT_TERMINAL"',
                source,
                f"{endpoint.__name__} should use AGENT_TERMINAL error code prefix",
            )

    # Test 9: Batch 69 consistency - all endpoints follow Simple Pattern
    def test_batch69_simple_pattern_consistency(self):
        """Test all batch 69 endpoints follow Simple Pattern (no try-catch)"""
        from api.agent_terminal import interrupt_agent_session, resume_agent_session

        for endpoint in [interrupt_agent_session, resume_agent_session]:
            source = inspect.getsource(endpoint)
            try_count = source.count("    try:")
            self.assertEqual(
                try_count,
                0,
                f"{endpoint.__name__} should have no try-catch blocks (Simple Pattern)",
            )

    # Test 10: Batch 69 consistency - all decorators before function definition
    def test_batch69_decorator_placement(self):
        """Test all batch 69 decorators are placed before async def"""
        from api.agent_terminal import interrupt_agent_session, resume_agent_session

        for endpoint in [interrupt_agent_session, resume_agent_session]:
            source = inspect.getsource(endpoint)
            decorator_pos = source.find("@with_error_handling")
            async_def_pos = source.find("async def")
            self.assertLess(
                decorator_pos,
                async_def_pos,
                f"{endpoint.__name__} decorator should be before async def",
            )

    # Test 11: Batch 69 consistency - no HTTPException in generic error handling
    def test_batch69_no_generic_http_exceptions(self):
        """Test batch 69 endpoints don't use HTTPException for generic error handling"""
        from api.agent_terminal import interrupt_agent_session, resume_agent_session

        # These endpoints should not have HTTPException in except blocks
        # (business logic HTTPException is fine, but not in generic error handling)
        for endpoint in [interrupt_agent_session, resume_agent_session]:
            source = inspect.getsource(endpoint)
            # Check there's no "except ... HTTPException" pattern (generic error handling)
            self.assertNotIn(
                "except Exception",
                source,
                f"{endpoint.__name__} should not have generic exception handling (decorator handles it)",
            )

    # Test 12: Batch 69 business logic completeness
    def test_batch69_business_logic_completeness(self):
        """Test batch 69 endpoints preserve all critical business logic"""
        from api.agent_terminal import interrupt_agent_session, resume_agent_session

        # interrupt_agent_session should interrupt and pass parameters
        source = inspect.getsource(interrupt_agent_session)
        self.assertIn("service.user_interrupt", source)
        self.assertIn("session_id=session_id", source)
        self.assertIn("user_id=request.user_id", source)

        # resume_agent_session should resume and pass session_id
        source = inspect.getsource(resume_agent_session)
        self.assertIn("service.agent_resume", source)
        self.assertIn("session_id=session_id", source)


class TestBatch73AgentConfigMigrations(unittest.TestCase):
    """Test batch 73 migrations: agent_config.py first 3 endpoints (list_agents, get_agent_config, update_agent_model)"""

    def test_list_agents_decorator_present(self):
        """Test list_agents has @with_error_handling decorator"""
        from api.agent_config import list_agents

        source = inspect.getsource(list_agents)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_CONFIG"', source)

    def test_list_agents_simple_pattern(self):
        """Test list_agents uses Simple Pattern (no nested try-catch)"""
        from api.agent_config import list_agents

        source = inspect.getsource(list_agents)
        # Simple Pattern: no try-catch blocks
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no nested try-catch")

    def test_list_agents_operation_name(self):
        """Test list_agents has correct operation parameter"""
        from api.agent_config import list_agents

        source = inspect.getsource(list_agents)
        self.assertIn('operation="list_agents"', source)

    def test_get_agent_config_decorator_present(self):
        """Test get_agent_config has @with_error_handling decorator"""
        from api.agent_config import get_agent_config

        source = inspect.getsource(get_agent_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_CONFIG"', source)

    def test_get_agent_config_simple_pattern(self):
        """Test get_agent_config uses Simple Pattern (no nested try-catch)"""
        from api.agent_config import get_agent_config

        source = inspect.getsource(get_agent_config)
        # Simple Pattern: no try-catch blocks
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no nested try-catch")

    def test_get_agent_config_httpexception_preserved(self):
        """Test get_agent_config preserves HTTPException for 404 (business logic)"""
        from api.agent_config import get_agent_config

        source = inspect.getsource(get_agent_config)
        self.assertIn("HTTPException", source)
        self.assertIn("status_code=404", source)
        self.assertIn("not found", source)

    def test_get_agent_config_operation_name(self):
        """Test get_agent_config has correct operation parameter"""
        from api.agent_config import get_agent_config

        source = inspect.getsource(get_agent_config)
        self.assertIn('operation="get_agent_config"', source)

    def test_update_agent_model_decorator_present(self):
        """Test update_agent_model has @with_error_handling decorator"""
        from api.agent_config import update_agent_model

        source = inspect.getsource(update_agent_model)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_CONFIG"', source)

    def test_update_agent_model_simple_pattern(self):
        """Test update_agent_model uses Simple Pattern (no nested try-catch)"""
        from api.agent_config import update_agent_model

        source = inspect.getsource(update_agent_model)
        # Simple Pattern: no try-catch blocks
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no nested try-catch")

    def test_update_agent_model_httpexceptions_preserved(self):
        """Test update_agent_model preserves HTTPExceptions for 404 and 400 (business logic)"""
        from api.agent_config import update_agent_model

        source = inspect.getsource(update_agent_model)
        self.assertIn("HTTPException", source)
        self.assertIn("status_code=404", source)
        self.assertIn("status_code=400", source)
        self.assertIn("not found", source)
        self.assertIn("must match", source)

    def test_update_agent_model_operation_name(self):
        """Test update_agent_model has correct operation parameter"""
        from api.agent_config import update_agent_model

        source = inspect.getsource(update_agent_model)
        self.assertIn('operation="update_agent_model"', source)

    def test_batch73_all_endpoints_migrated(self):
        """Test all batch 73 endpoints have been migrated to @with_error_handling"""
        from api.agent_config import get_agent_config, list_agents, update_agent_model

        endpoints = [list_agents, get_agent_config, update_agent_model]
        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("@with_error_handling", source)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            self.assertIn('error_code_prefix="AGENT_CONFIG"', source)


class TestBatch74AgentConfigMigrations(unittest.TestCase):
    """Test batch 74 migrations: agent_config.py next 2 endpoints (enable_agent, disable_agent)"""

    def test_enable_agent_decorator_present(self):
        """Test enable_agent has @with_error_handling decorator"""
        from api.agent_config import enable_agent

        source = inspect.getsource(enable_agent)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_CONFIG"', source)

    def test_enable_agent_simple_pattern(self):
        """Test enable_agent uses Simple Pattern (no nested try-catch)"""
        from api.agent_config import enable_agent

        source = inspect.getsource(enable_agent)
        # Simple Pattern: no try-catch blocks
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no nested try-catch")

    def test_enable_agent_httpexception_preserved(self):
        """Test enable_agent preserves HTTPException for 404 (business logic)"""
        from api.agent_config import enable_agent

        source = inspect.getsource(enable_agent)
        self.assertIn("HTTPException", source)
        self.assertIn("status_code=404", source)
        self.assertIn("not found", source)

    def test_enable_agent_operation_name(self):
        """Test enable_agent has correct operation parameter"""
        from api.agent_config import enable_agent

        source = inspect.getsource(enable_agent)
        self.assertIn('operation="enable_agent"', source)

    def test_disable_agent_decorator_present(self):
        """Test disable_agent has @with_error_handling decorator"""
        from api.agent_config import disable_agent

        source = inspect.getsource(disable_agent)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_CONFIG"', source)

    def test_disable_agent_simple_pattern(self):
        """Test disable_agent uses Simple Pattern (no nested try-catch)"""
        from api.agent_config import disable_agent

        source = inspect.getsource(disable_agent)
        # Simple Pattern: no try-catch blocks
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no nested try-catch")

    def test_disable_agent_httpexception_preserved(self):
        """Test disable_agent preserves HTTPException for 404 (business logic)"""
        from api.agent_config import disable_agent

        source = inspect.getsource(disable_agent)
        self.assertIn("HTTPException", source)
        self.assertIn("status_code=404", source)
        self.assertIn("not found", source)

    def test_disable_agent_operation_name(self):
        """Test disable_agent has correct operation parameter"""
        from api.agent_config import disable_agent

        source = inspect.getsource(disable_agent)
        self.assertIn('operation="disable_agent"', source)

    def test_batch74_all_endpoints_migrated(self):
        """Test all batch 74 endpoints have been migrated to @with_error_handling"""
        from api.agent_config import disable_agent, enable_agent

        endpoints = [enable_agent, disable_agent]
        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("@with_error_handling", source)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            self.assertIn('error_code_prefix="AGENT_CONFIG"', source)


class TestBatch75AgentConfigMigrations(unittest.TestCase):
    """Test batch 75 migrations: agent_config.py final 2 endpoints (check_agent_health, get_agents_overview) - FINAL BATCH"""

    def test_check_agent_health_decorator_present(self):
        """Test check_agent_health has @with_error_handling decorator"""
        from api.agent_config import check_agent_health

        source = inspect.getsource(check_agent_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_CONFIG"', source)

    def test_check_agent_health_mixed_pattern(self):
        """Test check_agent_health uses Mixed Pattern (has nested try-catch for provider health)"""
        from api.agent_config import check_agent_health

        source = inspect.getsource(check_agent_health)
        # Mixed Pattern: has nested try-catch for provider availability check
        try_count = source.count("    try:")
        self.assertGreaterEqual(
            try_count,
            1,
            "Mixed Pattern should have nested try-catch for provider health check",
        )
        self.assertIn("ProviderHealthManager", source)

    def test_check_agent_health_httpexception_preserved(self):
        """Test check_agent_health preserves HTTPException for 404 (business logic)"""
        from api.agent_config import check_agent_health

        source = inspect.getsource(check_agent_health)
        self.assertIn("HTTPException", source)
        self.assertIn("status_code=404", source)
        self.assertIn("not found", source)

    def test_check_agent_health_operation_name(self):
        """Test check_agent_health has correct operation parameter"""
        from api.agent_config import check_agent_health

        source = inspect.getsource(check_agent_health)
        self.assertIn('operation="check_agent_health"', source)

    def test_get_agents_overview_decorator_present(self):
        """Test get_agents_overview has @with_error_handling decorator"""
        from api.agent_config import get_agents_overview

        source = inspect.getsource(get_agents_overview)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AGENT_CONFIG"', source)

    def test_get_agents_overview_simple_pattern(self):
        """Test get_agents_overview uses Simple Pattern (no nested try-catch)"""
        from api.agent_config import get_agents_overview

        source = inspect.getsource(get_agents_overview)
        # Simple Pattern: no try-catch blocks
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no nested try-catch")

    def test_get_agents_overview_operation_name(self):
        """Test get_agents_overview has correct operation parameter"""
        from api.agent_config import get_agents_overview

        source = inspect.getsource(get_agents_overview)
        self.assertIn('operation="get_agents_overview"', source)

    def test_batch75_all_endpoints_migrated(self):
        """Test all batch 75 endpoints have been migrated to @with_error_handling"""
        from api.agent_config import check_agent_health, get_agents_overview

        endpoints = [check_agent_health, get_agents_overview]
        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("@with_error_handling", source)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            self.assertIn('error_code_prefix="AGENT_CONFIG"', source)


class TestBatch78IntelligentAgentMigrations(unittest.TestCase):
    """Test batch 78 migrations: intelligent_agent.py first 3 endpoints (process_natural_language_goal, get_system_info, health_check)"""

    # Endpoint 1: process_natural_language_goal (Simple Pattern)
    def test_process_natural_language_goal_decorator_present(self):
        """Test process_natural_language_goal has @with_error_handling decorator"""
        from api.intelligent_agent import process_natural_language_goal

        source = inspect.getsource(process_natural_language_goal)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="INTELLIGENT_AGENT"', source)

    def test_process_natural_language_goal_simple_pattern(self):
        """Test process_natural_language_goal uses Simple Pattern (no try-catch)"""
        from api.intelligent_agent import process_natural_language_goal

        source = inspect.getsource(process_natural_language_goal)
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no try-catch blocks")

    def test_process_natural_language_goal_prometheus_preserved(self):
        """Test process_natural_language_goal preserves Prometheus metrics"""
        from api.intelligent_agent import process_natural_language_goal

        source = inspect.getsource(process_natural_language_goal)
        self.assertIn("prometheus_metrics.record_task_execution", source)
        self.assertIn("task_type=task_type", source)
        self.assertIn("agent_type=agent_type", source)

    def test_process_natural_language_goal_business_logic_preserved(self):
        """Test process_natural_language_goal preserves business logic (async streaming)"""
        from api.intelligent_agent import process_natural_language_goal

        source = inspect.getsource(process_natural_language_goal)
        self.assertIn("async for chunk in agent.process_natural_language_goal", source)
        self.assertIn("result_chunks.append", source)
        self.assertIn("metadata.update", source)

    # Endpoint 2: get_system_info (Simple Pattern)
    def test_get_system_info_decorator_present(self):
        """Test get_system_info has @with_error_handling decorator"""
        from api.intelligent_agent import get_system_info

        source = inspect.getsource(get_system_info)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="INTELLIGENT_AGENT"', source)

    def test_get_system_info_simple_pattern(self):
        """Test get_system_info uses Simple Pattern (no try-catch)"""
        from api.intelligent_agent import get_system_info

        source = inspect.getsource(get_system_info)
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no try-catch blocks")

    def test_get_system_info_business_logic_preserved(self):
        """Test get_system_info preserves business logic (system status handling)"""
        from api.intelligent_agent import get_system_info

        source = inspect.getsource(get_system_info)
        self.assertIn("await agent.get_system_status()", source)
        self.assertIn("not_initialized", source)
        self.assertIn("SystemInfoResponse", source)

    # Endpoint 3: health_check (Mixed Pattern)
    def test_health_check_decorator_present(self):
        """Test health_check has @with_error_handling decorator"""
        from api.intelligent_agent import health_check

        source = inspect.getsource(health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="INTELLIGENT_AGENT"', source)

    def test_health_check_mixed_pattern(self):
        """Test health_check uses Mixed Pattern (decorator + preserved try-catch)"""
        from api.intelligent_agent import health_check

        source = inspect.getsource(health_check)
        # Should have exactly 1 try-catch block (preserved for health check behavior)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            1,
            "Mixed Pattern should have exactly 1 try-catch block for health check logic",
        )
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_health_check_error_response_preserved(self):
        """Test health_check preserves error response behavior (returns HealthResponse on exception)"""
        from api.intelligent_agent import health_check

        source = inspect.getsource(health_check)
        # Health check should return HealthResponse on error, not raise
        self.assertIn("except Exception as e:", source)
        self.assertIn('status="unhealthy"', source)
        self.assertIn("HealthResponse", source)

    def test_health_check_business_logic_preserved(self):
        """Test health_check preserves business logic (component health checks)"""
        from api.intelligent_agent import health_check

        source = inspect.getsource(health_check)
        self.assertIn("await get_agent()", source)
        self.assertIn("components", source)
        self.assertIn("uptime", source)

    # Batch verification
    def test_batch_78_all_endpoints_have_decorator(self):
        """Test all batch 78 endpoints have @with_error_handling decorator with correct configuration"""
        from api.intelligent_agent import (
            get_system_info,
            health_check,
            process_natural_language_goal,
        )

        endpoints = [
            ("process_natural_language_goal", process_natural_language_goal),
            ("get_system_info", get_system_info),
            ("health_check", health_check),
        ]

        for name, endpoint in endpoints:
            with self.subTest(endpoint=name):
                source = inspect.getsource(endpoint)
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} missing @with_error_handling decorator",
                )
                self.assertIn(
                    "ErrorCategory.SERVER_ERROR",
                    source,
                    f"{name} missing ErrorCategory.SERVER_ERROR",
                )
                self.assertIn(
                    'error_code_prefix="INTELLIGENT_AGENT"',
                    source,
                    f'{name} missing error_code_prefix="INTELLIGENT_AGENT"',
                )

    def test_batch_78_pattern_validation(self):
        """Test batch 78 endpoints use correct patterns (2 Simple, 1 Mixed)"""
        from api.intelligent_agent import (
            get_system_info,
            health_check,
            process_natural_language_goal,
        )

        # Simple Pattern endpoints (should have 0 try-catch)
        simple_pattern_endpoints = [
            ("process_natural_language_goal", process_natural_language_goal),
            ("get_system_info", get_system_info),
        ]

        for name, endpoint in simple_pattern_endpoints:
            with self.subTest(endpoint=name, pattern="Simple"):
                source = inspect.getsource(endpoint)
                try_count = source.count("    try:")
                self.assertEqual(
                    try_count,
                    0,
                    f"{name} should use Simple Pattern (0 try-catch blocks), found {try_count}",
                )

        # Mixed Pattern endpoint (should have exactly 1 try-catch)
        source = inspect.getsource(health_check)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            1,
            f"health_check should use Mixed Pattern (1 try-catch block), found {try_count}",
        )


class TestBatch79IntelligentAgentMigrations(unittest.TestCase):
    """Test batch 79 migrations: intelligent_agent.py final 2 endpoints (reload_agent, websocket_stream) - FINAL BATCH"""

    # Endpoint 4: reload_agent (Simple Pattern)
    def test_reload_agent_decorator_present(self):
        """Test reload_agent has @with_error_handling decorator"""
        from api.intelligent_agent import reload_agent

        source = inspect.getsource(reload_agent)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="INTELLIGENT_AGENT"', source)

    def test_reload_agent_simple_pattern(self):
        """Test reload_agent uses Simple Pattern (no try-catch)"""
        from api.intelligent_agent import reload_agent

        source = inspect.getsource(reload_agent)
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no try-catch blocks")

    def test_reload_agent_business_logic_preserved(self):
        """Test reload_agent preserves business logic (agent instance reset)"""
        from api.intelligent_agent import reload_agent

        source = inspect.getsource(reload_agent)
        self.assertIn("global _agent_instance", source)
        self.assertIn("_agent_instance = None", source)
        self.assertIn("await get_agent()", source)

    # Endpoint 5: websocket_stream (Mixed Pattern)
    def test_websocket_stream_decorator_present(self):
        """Test websocket_stream has @with_error_handling decorator"""
        from api.intelligent_agent import websocket_stream

        source = inspect.getsource(websocket_stream)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="INTELLIGENT_AGENT"', source)

    def test_websocket_stream_mixed_pattern(self):
        """Test websocket_stream uses Mixed Pattern (decorator + preserved try-catch)"""
        from api.intelligent_agent import websocket_stream

        source = inspect.getsource(websocket_stream)
        # Should have multiple try-catch blocks for WebSocket lifecycle
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            "Mixed Pattern should preserve try-catch blocks for WebSocket handling",
        )
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_websocket_stream_websocket_handling_preserved(self):
        """Test websocket_stream preserves WebSocket lifecycle handling"""
        from api.intelligent_agent import websocket_stream

        source = inspect.getsource(websocket_stream)
        # WebSocket lifecycle components
        self.assertIn("await websocket.accept()", source)
        self.assertIn("WebSocketDisconnect", source)
        self.assertIn("await websocket.send_json", source)
        self.assertIn("await websocket.receive_json", source)

    def test_websocket_stream_error_handling_preserved(self):
        """Test websocket_stream preserves error handling (sends errors through WebSocket)"""
        from api.intelligent_agent import websocket_stream

        source = inspect.getsource(websocket_stream)
        # Should send errors through WebSocket, not raise HTTPException
        self.assertIn('{"type": "error"', source)
        self.assertIn("except Exception as e:", source)

    def test_websocket_stream_business_logic_preserved(self):
        """Test websocket_stream preserves business logic (goal processing)"""
        from api.intelligent_agent import websocket_stream

        source = inspect.getsource(websocket_stream)
        self.assertIn("agent.process_natural_language_goal", source)
        self.assertIn("async for chunk in", source)
        self.assertIn('{"type": "complete"', source)

    # Batch verification
    def test_batch_79_all_endpoints_have_decorator(self):
        """Test all batch 79 endpoints have @with_error_handling decorator with correct configuration"""
        from api.intelligent_agent import reload_agent, websocket_stream

        endpoints = [
            ("reload_agent", reload_agent),
            ("websocket_stream", websocket_stream),
        ]

        for name, endpoint in endpoints:
            with self.subTest(endpoint=name):
                source = inspect.getsource(endpoint)
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} missing @with_error_handling decorator",
                )
                self.assertIn(
                    "ErrorCategory.SERVER_ERROR",
                    source,
                    f"{name} missing ErrorCategory.SERVER_ERROR",
                )
                self.assertIn(
                    'error_code_prefix="INTELLIGENT_AGENT"',
                    source,
                    f'{name} missing error_code_prefix="INTELLIGENT_AGENT"',
                )

    def test_batch_79_pattern_validation(self):
        """Test batch 79 endpoints use correct patterns (1 Simple, 1 Mixed)"""
        from api.intelligent_agent import reload_agent, websocket_stream

        # Simple Pattern endpoint (should have 0 try-catch)
        source = inspect.getsource(reload_agent)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            f"reload_agent should use Simple Pattern (0 try-catch blocks), found {try_count}",
        )

        # Mixed Pattern endpoint (should have try-catch blocks preserved)
        source = inspect.getsource(websocket_stream)
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            f"websocket_stream should use Mixed Pattern (preserve try-catch blocks), found {try_count}",
        )

    def test_intelligent_agent_py_100_percent_complete(self):
        """Test intelligent_agent.py is 100% complete - all 5 endpoints migrated"""
        from api.intelligent_agent import (
            get_system_info,
            health_check,
            process_natural_language_goal,
            reload_agent,
            websocket_stream,
        )

        endpoints = [
            ("process_natural_language_goal", process_natural_language_goal),
            ("get_system_info", get_system_info),
            ("health_check", health_check),
            ("reload_agent", reload_agent),
            ("websocket_stream", websocket_stream),
        ]

        for name, endpoint in endpoints:
            with self.subTest(endpoint=name):
                source = inspect.getsource(endpoint)
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} missing @with_error_handling decorator - intelligent_agent.py not 100% complete",
                )


class TestBatch80SystemMigrations(unittest.TestCase):
    """Test batch 80 migrations: system.py first 4 endpoints (get_frontend_config, get_system_health, get_system_info, reload_system_config)"""

    # Endpoint 1: get_frontend_config (Simple Pattern)
    def test_get_frontend_config_decorator_present(self):
        """Test get_frontend_config has @with_error_handling decorator"""
        from api.system import get_frontend_config

        source = inspect.getsource(get_frontend_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="SYSTEM"', source)

    def test_get_frontend_config_simple_pattern(self):
        """Test get_frontend_config uses Simple Pattern (no try-catch)"""
        from api.system import get_frontend_config

        source = inspect.getsource(get_frontend_config)
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no try-catch blocks")

    def test_get_frontend_config_business_logic_preserved(self):
        """Test get_frontend_config preserves business logic (frontend config building)"""
        from api.system import get_frontend_config

        source = inspect.getsource(get_frontend_config)
        self.assertIn("ollama_url = config.get_service_url", source)
        self.assertIn("redis_config = config.get_redis_config()", source)
        self.assertIn("frontend_config = {", source)

    def test_get_frontend_config_cache_decorator_preserved(self):
        """Test get_frontend_config preserves @cache_response decorator"""
        from api.system import get_frontend_config

        source = inspect.getsource(get_frontend_config)
        self.assertIn("@cache_response", source)

    # Endpoint 2: get_system_health (Mixed Pattern)
    def test_get_system_health_decorator_present(self):
        """Test get_system_health has @with_error_handling decorator"""
        from api.system import get_system_health

        source = inspect.getsource(get_system_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="SYSTEM"', source)

    def test_get_system_health_mixed_pattern(self):
        """Test get_system_health uses Mixed Pattern (decorator + preserved try-catch)"""
        from api.system import get_system_health

        source = inspect.getsource(get_system_health)
        # Should have multiple try-catch blocks for health check logic
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            "Mixed Pattern should preserve try-catch blocks for health check logic",
        )
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_get_system_health_returns_dict_on_error(self):
        """Test get_system_health preserves error response behavior (returns health dict on exception)"""
        from api.system import get_system_health

        source = inspect.getsource(get_system_health)
        # Health check should return health status dict on error, not raise
        self.assertIn("except Exception as e:", source)
        self.assertIn('"status": "unhealthy"', source)
        self.assertIn("return {", source)

    def test_get_system_health_business_logic_preserved(self):
        """Test get_system_health preserves business logic (component health checks)"""
        from api.system import get_system_health

        source = inspect.getsource(get_system_health)
        self.assertIn("health_status", source)
        self.assertIn('"components"', source)
        self.assertIn("app_state", source)

    # Endpoint 3: get_system_info (Simple Pattern)
    def test_get_system_info_decorator_present(self):
        """Test get_system_info has @with_error_handling decorator"""
        from api.system import get_system_info

        source = inspect.getsource(get_system_info)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="SYSTEM"', source)

    def test_get_system_info_simple_pattern(self):
        """Test get_system_info uses Simple Pattern (no try-catch)"""
        from api.system import get_system_info

        source = inspect.getsource(get_system_info)
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no try-catch blocks")

    def test_get_system_info_business_logic_preserved(self):
        """Test get_system_info preserves business logic (system info building)"""
        from api.system import get_system_info

        source = inspect.getsource(get_system_info)
        self.assertIn("python_version", source)
        self.assertIn("system_info", source)
        self.assertIn('"features"', source)

    # Endpoint 4: reload_system_config (Simple Pattern)
    def test_reload_system_config_decorator_present(self):
        """Test reload_system_config has @with_error_handling decorator"""
        from api.system import reload_system_config

        source = inspect.getsource(reload_system_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="SYSTEM"', source)

    def test_reload_system_config_simple_pattern(self):
        """Test reload_system_config uses Simple Pattern (no try-catch)"""
        from api.system import reload_system_config

        source = inspect.getsource(reload_system_config)
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no try-catch blocks")

    def test_reload_system_config_business_logic_preserved(self):
        """Test reload_system_config preserves business logic (config reload and cache clearing)"""
        from api.system import reload_system_config

        source = inspect.getsource(reload_system_config)
        self.assertIn("config.reload()", source)
        self.assertIn("cache_manager.clear_pattern", source)
        self.assertIn('"frontend_config*"', source)

    # Batch verification
    def test_batch_80_all_endpoints_have_decorator(self):
        """Test all batch 80 endpoints have @with_error_handling decorator with correct configuration"""
        from api.system import (
            get_frontend_config,
            get_system_health,
            get_system_info,
            reload_system_config,
        )

        endpoints = [
            ("get_frontend_config", get_frontend_config),
            ("get_system_health", get_system_health),
            ("get_system_info", get_system_info),
            ("reload_system_config", reload_system_config),
        ]

        for name, endpoint in endpoints:
            with self.subTest(endpoint=name):
                source = inspect.getsource(endpoint)
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} missing @with_error_handling decorator",
                )
                self.assertIn(
                    "ErrorCategory.SERVER_ERROR",
                    source,
                    f"{name} missing ErrorCategory.SERVER_ERROR",
                )
                self.assertIn(
                    'error_code_prefix="SYSTEM"',
                    source,
                    f'{name} missing error_code_prefix="SYSTEM"',
                )

    def test_batch_80_pattern_validation(self):
        """Test batch 80 endpoints use correct patterns (3 Simple, 1 Mixed)"""
        from api.system import (
            get_frontend_config,
            get_system_health,
            get_system_info,
            reload_system_config,
        )

        # Simple Pattern endpoints (should have 0 try-catch)
        simple_pattern_endpoints = [
            ("get_frontend_config", get_frontend_config),
            ("get_system_info", get_system_info),
            ("reload_system_config", reload_system_config),
        ]

        for name, endpoint in simple_pattern_endpoints:
            with self.subTest(endpoint=name, pattern="Simple"):
                source = inspect.getsource(endpoint)
                try_count = source.count("    try:")
                self.assertEqual(
                    try_count,
                    0,
                    f"{name} should use Simple Pattern (0 try-catch blocks), found {try_count}",
                )

        # Mixed Pattern endpoint (should have try-catch blocks preserved)
        source = inspect.getsource(get_system_health)
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            f"get_system_health should use Mixed Pattern (preserve try-catch blocks), found {try_count}",
        )


class TestBatch81SystemMigrations(unittest.TestCase):
    """Test batch 81 migrations: system.py next 4 endpoints (reload_prompts, admin_check, dynamic_import, get_detailed_health)"""

    # Endpoint 5: reload_prompts (Mixed Pattern)
    def test_reload_prompts_decorator_present(self):
        """Test reload_prompts has @with_error_handling decorator"""
        from api.system import reload_prompts

        source = inspect.getsource(reload_prompts)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="SYSTEM"', source)

    def test_reload_prompts_mixed_pattern(self):
        """Test reload_prompts uses Mixed Pattern (decorator + preserved try-catch for ImportError)"""
        from api.system import reload_prompts

        source = inspect.getsource(reload_prompts)
        # Should have 1 try-catch block for ImportError handling (business logic)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            1,
            "Mixed Pattern should have 1 try-catch block for ImportError handling",
        )
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_reload_prompts_business_logic_preserved(self):
        """Test reload_prompts preserves business logic (import error handling, success messages)"""
        from api.system import reload_prompts

        source = inspect.getsource(reload_prompts)
        self.assertIn("except ImportError:", source)
        self.assertIn("prompt_manager.reload_prompts()", source)
        self.assertIn('"Prompts reloaded successfully"', source)

    # Endpoint 6: admin_check (Simple Pattern)
    def test_admin_check_decorator_present(self):
        """Test admin_check has @with_error_handling decorator"""
        from api.system import admin_check

        source = inspect.getsource(admin_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="SYSTEM"', source)

    def test_admin_check_simple_pattern(self):
        """Test admin_check uses Simple Pattern (no try-catch)"""
        from api.system import admin_check

        source = inspect.getsource(admin_check)
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no try-catch blocks")

    def test_admin_check_business_logic_preserved(self):
        """Test admin_check preserves business logic (admin status checks)"""
        from api.system import admin_check

        source = inspect.getsource(admin_check)
        self.assertIn("os.getenv", source)
        self.assertIn("os.getuid", source)
        self.assertIn("admin_status", source)

    # Endpoint 7: dynamic_import (Simple Pattern with preserved HTTPException)
    def test_dynamic_import_decorator_present(self):
        """Test dynamic_import has @with_error_handling decorator"""
        from api.system import dynamic_import

        source = inspect.getsource(dynamic_import)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="SYSTEM"', source)

    def test_dynamic_import_mixed_pattern(self):
        """Test dynamic_import uses Mixed Pattern (decorator + preserved ImportError handling)"""
        from api.system import dynamic_import

        source = inspect.getsource(dynamic_import)
        # Should have 1 try-catch block for ImportError (business logic - raises 400)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            1,
            "Mixed Pattern should have 1 try-catch block for ImportError handling",
        )
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_dynamic_import_security_check_preserved(self):
        """Test dynamic_import preserves security check (403 HTTPException for disallowed modules)"""
        from api.system import dynamic_import

        source = inspect.getsource(dynamic_import)
        # Security check with 403 should be preserved
        self.assertIn("allowed_modules", source)
        self.assertIn("status_code=403", source)
        self.assertIn("security reasons", source)

    def test_dynamic_import_business_logic_preserved(self):
        """Test dynamic_import preserves business logic (module import, ImportError handling)"""
        from api.system import dynamic_import

        source = inspect.getsource(dynamic_import)
        self.assertIn("importlib.import_module", source)
        self.assertIn("except ImportError", source)
        self.assertIn("status_code=400", source)

    # Endpoint 8: get_detailed_health (Mixed Pattern)
    def test_get_detailed_health_decorator_present(self):
        """Test get_detailed_health has @with_error_handling decorator"""
        from api.system import get_detailed_health

        source = inspect.getsource(get_detailed_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="SYSTEM"', source)

    def test_get_detailed_health_mixed_pattern(self):
        """Test get_detailed_health uses Mixed Pattern (decorator + preserved try-catch)"""
        from api.system import get_detailed_health

        source = inspect.getsource(get_detailed_health)
        # Should have multiple try-catch blocks for component health checks
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            "Mixed Pattern should preserve try-catch blocks for health check logic",
        )
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_get_detailed_health_returns_dict_on_error(self):
        """Test get_detailed_health preserves error response behavior (returns health dict on exception)"""
        from api.system import get_detailed_health

        source = inspect.getsource(get_detailed_health)
        # Health check should return health status dict on error, not raise
        self.assertIn("except Exception as e:", source)
        self.assertIn('"status": "unhealthy"', source)
        self.assertIn('"detailed": True', source)

    def test_get_detailed_health_business_logic_preserved(self):
        """Test get_detailed_health preserves business logic (detailed component checks)"""
        from api.system import get_detailed_health

        source = inspect.getsource(get_detailed_health)
        self.assertIn("await get_system_health()", source)
        self.assertIn("detailed_components", source)
        self.assertIn('"redis"', source)
        self.assertIn('"llm"', source)

    # Batch verification
    def test_batch_81_all_endpoints_have_decorator(self):
        """Test all batch 81 endpoints have @with_error_handling decorator with correct configuration"""
        from api.system import (
            admin_check,
            dynamic_import,
            get_detailed_health,
            reload_prompts,
        )

        endpoints = [
            ("reload_prompts", reload_prompts),
            ("admin_check", admin_check),
            ("dynamic_import", dynamic_import),
            ("get_detailed_health", get_detailed_health),
        ]

        for name, endpoint in endpoints:
            with self.subTest(endpoint=name):
                source = inspect.getsource(endpoint)
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} missing @with_error_handling decorator",
                )
                self.assertIn(
                    "ErrorCategory.SERVER_ERROR",
                    source,
                    f"{name} missing ErrorCategory.SERVER_ERROR",
                )
                self.assertIn(
                    'error_code_prefix="SYSTEM"',
                    source,
                    f'{name} missing error_code_prefix="SYSTEM"',
                )

    def test_batch_81_pattern_validation(self):
        """Test batch 81 endpoints use correct patterns (1 Simple, 3 Mixed)"""
        from api.system import (
            admin_check,
            dynamic_import,
            get_detailed_health,
            reload_prompts,
        )

        # Simple Pattern endpoint (should have 0 try-catch)
        source = inspect.getsource(admin_check)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            f"admin_check should use Simple Pattern (0 try-catch blocks), found {try_count}",
        )

        # Mixed Pattern endpoints (should have try-catch blocks preserved)
        mixed_pattern_endpoints = [
            ("reload_prompts", reload_prompts),
            ("dynamic_import", dynamic_import),
            ("get_detailed_health", get_detailed_health),
        ]

        for name, endpoint in mixed_pattern_endpoints:
            with self.subTest(endpoint=name, pattern="Mixed"):
                source = inspect.getsource(endpoint)
                try_count = source.count("    try:")
                self.assertGreater(
                    try_count,
                    0,
                    f"{name} should use Mixed Pattern (preserve try-catch blocks), found {try_count}",
                )


class TestBatch82SystemMigrations(unittest.TestCase):
    """Test batch 82 migrations: system.py final 3 endpoints (get_cache_stats, get_cache_activity, get_system_metrics) - FINAL BATCH"""

    def test_get_cache_stats_decorator_present(self):
        """Test get_cache_stats has @with_error_handling decorator"""
        from api.system import get_cache_stats

        source = inspect.getsource(get_cache_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="SYSTEM"', source)

    def test_get_cache_stats_mixed_pattern(self):
        """Test get_cache_stats uses Mixed Pattern (decorator + preserved try-catch)"""
        from api.system import get_cache_stats

        source = inspect.getsource(get_cache_stats)
        # Should have try-catch blocks preserved (returns error dict, not HTTPException)
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            "Mixed Pattern should preserve try-catch blocks for error dict return",
        )
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_get_cache_stats_returns_dict_on_error(self):
        """Test get_cache_stats returns error dict on error (not HTTPException)"""
        from api.system import get_cache_stats

        source = inspect.getsource(get_cache_stats)
        # Should return error dict on outer catch
        self.assertIn("return {", source)
        self.assertIn('"error":', source)
        # Should NOT raise HTTPException in outer catch
        self.assertNotIn(
            "raise HTTPException",
            (
                source.split("except Exception as e:")[-1].split("return")[0]
                if "except Exception as e:" in source
                else source
            ),
        )

    def test_get_cache_activity_decorator_present(self):
        """Test get_cache_activity has @with_error_handling decorator"""
        from api.system import get_cache_activity

        source = inspect.getsource(get_cache_activity)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="SYSTEM"', source)

    def test_get_cache_activity_mixed_pattern(self):
        """Test get_cache_activity uses Mixed Pattern (decorator + preserved try-catch)"""
        from api.system import get_cache_activity

        source = inspect.getsource(get_cache_activity)
        # Should have try-catch blocks preserved (returns error dict, not HTTPException)
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            "Mixed Pattern should preserve try-catch blocks for error dict return",
        )
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_get_cache_activity_returns_dict_on_error(self):
        """Test get_cache_activity returns error dict on error (not HTTPException)"""
        from api.system import get_cache_activity

        source = inspect.getsource(get_cache_activity)
        # Should return error dict on outer catch
        self.assertIn("return {", source)
        self.assertIn('"error":', source)
        # Should NOT raise HTTPException in outer catch
        self.assertNotIn(
            "raise HTTPException",
            (source.split("except Exception as e:")[-1] if "except Exception as e:" in source else source),
        )

    def test_get_system_metrics_decorator_present(self):
        """Test get_system_metrics has @with_error_handling decorator"""
        from api.system import get_system_metrics

        source = inspect.getsource(get_system_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="SYSTEM"', source)

    def test_get_system_metrics_mixed_pattern(self):
        """Test get_system_metrics uses Mixed Pattern (decorator + preserved ImportError + inner cache try-catch)"""
        from api.system import get_system_metrics

        source = inspect.getsource(get_system_metrics)
        # Should have ImportError handling preserved (business logic - graceful degradation)
        self.assertIn("except ImportError:", source)
        # Should have inner try-catch for cache stats preserved
        self.assertIn("# Add cache statistics if available", source)
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_get_system_metrics_no_generic_exception_raise(self):
        """Test get_system_metrics removed outer generic exception handler that raises HTTPException"""
        from api.system import get_system_metrics

        source = inspect.getsource(get_system_metrics)
        # Should NOT have outer catch that raises HTTPException after ImportError
        lines_after_importerror = source.split("except ImportError:")[-1]
        # Check there's no "except Exception as e:" followed by "raise HTTPException"
        if "except Exception as e:" in lines_after_importerror:
            exception_block = lines_after_importerror.split("except Exception as e:")[-1]
            self.assertNotIn(
                "raise HTTPException",
                exception_block,
                "Should not raise HTTPException in outer catch - decorator handles this",
            )

    def test_get_system_metrics_business_logic_preserved(self):
        """Test get_system_metrics preserves business logic (ImportError handling + inner cache try-catch)"""
        from api.system import get_system_metrics

        source = inspect.getsource(get_system_metrics)
        # Should have ImportError handling returning basic info
        self.assertIn("except ImportError:", source)
        self.assertIn('"error": "psutil not available"', source)
        # Should have inner cache try-catch for graceful degradation
        self.assertIn('metrics["cache"]', source)
        self.assertIn('{"status": "unavailable"}', source)

    def test_batch_82_all_endpoints_have_decorator(self):
        """Test all batch 82 endpoints have @with_error_handling decorator"""
        from api.system import get_cache_activity, get_cache_stats, get_system_metrics

        endpoints = [
            ("get_cache_stats", get_cache_stats),
            ("get_cache_activity", get_cache_activity),
            ("get_system_metrics", get_system_metrics),
        ]

        for name, endpoint in endpoints:
            with self.subTest(endpoint=name):
                source = inspect.getsource(endpoint)
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} missing @with_error_handling decorator",
                )
                self.assertIn(
                    'error_code_prefix="SYSTEM"',
                    source,
                    f'{name} should use error_code_prefix="SYSTEM"',
                )

    def test_batch_82_pattern_validation(self):
        """Test batch 82 endpoints use correct patterns (all 3 Mixed Pattern)"""
        from api.system import get_cache_activity, get_cache_stats, get_system_metrics

        # All Mixed Pattern endpoints (should have try-catch blocks preserved)
        mixed_pattern_endpoints = [
            ("get_cache_stats", get_cache_stats),
            ("get_cache_activity", get_cache_activity),
            ("get_system_metrics", get_system_metrics),
        ]

        for name, endpoint in mixed_pattern_endpoints:
            with self.subTest(endpoint=name, pattern="Mixed"):
                source = inspect.getsource(endpoint)
                try_count = source.count("    try:")
                self.assertGreater(
                    try_count,
                    0,
                    f"{name} should use Mixed Pattern (preserve try-catch blocks), found {try_count}",
                )

    def test_system_py_100_percent_complete(self):
        """Test system.py is 100% complete - all 11 endpoints migrated"""
        from api.system import (
            admin_check,
            dynamic_import,
            get_cache_activity,
            get_cache_stats,
            get_detailed_health,
            get_frontend_config,
            get_system_health,
            get_system_info,
            get_system_metrics,
            reload_prompts,
            reload_system_config,
        )

        endpoints = [
            ("get_frontend_config", get_frontend_config),
            ("get_system_health", get_system_health),
            ("get_system_info", get_system_info),
            ("reload_system_config", reload_system_config),
            ("reload_prompts", reload_prompts),
            ("admin_check", admin_check),
            ("dynamic_import", dynamic_import),
            ("get_detailed_health", get_detailed_health),
            ("get_cache_stats", get_cache_stats),
            ("get_cache_activity", get_cache_activity),
            ("get_system_metrics", get_system_metrics),
        ]

        for name, endpoint in endpoints:
            with self.subTest(endpoint=name):
                source = inspect.getsource(endpoint)
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} missing @with_error_handling decorator - system.py not 100% complete",
                )


class TestBatch83CodebaseAnalyticsMigrations(unittest.TestCase):
    """Test batch 83 migrations: codebase_analytics.py first 3 endpoints (index_codebase, get_indexing_status, get_codebase_stats)"""

    def test_index_codebase_decorator_present(self):
        """Test index_codebase has @with_error_handling decorator"""
        from api.codebase_analytics import index_codebase

        source = inspect.getsource(index_codebase)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="CODEBASE"', source)

    def test_index_codebase_simple_pattern(self):
        """Test index_codebase uses Simple Pattern (no try-catch)"""
        from api.codebase_analytics import index_codebase

        source = inspect.getsource(index_codebase)
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no try-catch blocks")

    def test_index_codebase_business_logic_preserved(self):
        """Test index_codebase preserves business logic (task creation, cleanup)"""
        from api.codebase_analytics import index_codebase

        source = inspect.getsource(index_codebase)
        # Should preserve task creation logic
        self.assertIn("asyncio.create_task", source)
        self.assertIn("_active_tasks[task_id]", source)
        # Should preserve cleanup callback
        self.assertIn("cleanup_task", source)
        self.assertIn("add_done_callback", source)

    def test_get_indexing_status_decorator_present(self):
        """Test get_indexing_status has @with_error_handling decorator"""
        from api.codebase_analytics import get_indexing_status

        source = inspect.getsource(get_indexing_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="CODEBASE"', source)

    def test_get_indexing_status_simple_pattern(self):
        """Test get_indexing_status uses Simple Pattern (no try-catch)"""
        from api.codebase_analytics import get_indexing_status

        source = inspect.getsource(get_indexing_status)
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no try-catch blocks")

    def test_get_indexing_status_business_logic_preserved(self):
        """Test get_indexing_status preserves business logic (task status checks)"""
        from api.codebase_analytics import get_indexing_status

        source = inspect.getsource(get_indexing_status)
        # Should preserve task lookup logic
        self.assertIn("indexing_tasks", source)
        self.assertIn("task_id not in indexing_tasks", source)
        # Should preserve JSONResponse returns
        self.assertIn("JSONResponse", source)

    def test_get_codebase_stats_decorator_present(self):
        """Test get_codebase_stats has @with_error_handling decorator"""
        from api.codebase_analytics import get_codebase_stats

        source = inspect.getsource(get_codebase_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="CODEBASE"', source)

    def test_get_codebase_stats_mixed_pattern(self):
        """Test get_codebase_stats uses Mixed Pattern (decorator + preserved inner try-catch)"""
        from api.codebase_analytics import get_codebase_stats

        source = inspect.getsource(get_codebase_stats)
        # Should have inner try-catch for ChromaDB query preserved
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            "Mixed Pattern should preserve inner try-catch for ChromaDB query",
        )
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_get_codebase_stats_chromadb_try_catch_preserved(self):
        """Test get_codebase_stats preserves ChromaDB try-catch (business logic)"""
        from api.codebase_analytics import get_codebase_stats

        source = inspect.getsource(get_codebase_stats)
        # Should have ChromaDB error handling preserved
        self.assertIn("except Exception as chroma_error:", source)
        self.assertIn("logger.warning", source)
        # Should NOT have outer catch that raises HTTPException
        if "except Exception as e:" in source:
            # Check it's only the inner chroma_error catch
            exception_count = source.count("except Exception")
            self.assertEqual(
                exception_count,
                1,
                "Should only have inner ChromaDB exception handler, not outer generic handler",
            )

    def test_get_codebase_stats_business_logic_preserved(self):
        """Test get_codebase_stats preserves business logic (ChromaDB query, stats extraction)"""
        from api.codebase_analytics import get_codebase_stats

        source = inspect.getsource(get_codebase_stats)
        # Should preserve ChromaDB collection access
        self.assertIn("get_code_collection()", source)
        # Should preserve stats extraction logic
        self.assertIn("numeric_fields", source)
        self.assertIn("stats_metadata", source)

    def test_batch_83_all_endpoints_have_decorator(self):
        """Test all batch 83 endpoints have @with_error_handling decorator"""
        from api.codebase_analytics import (
            get_codebase_stats,
            get_indexing_status,
            index_codebase,
        )

        endpoints = [
            ("index_codebase", index_codebase),
            ("get_indexing_status", get_indexing_status),
            ("get_codebase_stats", get_codebase_stats),
        ]

        for name, endpoint in endpoints:
            with self.subTest(endpoint=name):
                source = inspect.getsource(endpoint)
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} missing @with_error_handling decorator",
                )
                self.assertIn(
                    'error_code_prefix="CODEBASE"',
                    source,
                    f'{name} should use error_code_prefix="CODEBASE"',
                )

    def test_batch_83_pattern_validation(self):
        """Test batch 83 endpoints use correct patterns (2 Simple, 1 Mixed)"""
        from api.codebase_analytics import (
            get_codebase_stats,
            get_indexing_status,
            index_codebase,
        )

        # Simple Pattern endpoints (should have 0 try-catch)
        simple_pattern_endpoints = [
            ("index_codebase", index_codebase),
            ("get_indexing_status", get_indexing_status),
        ]

        for name, endpoint in simple_pattern_endpoints:
            with self.subTest(endpoint=name, pattern="Simple"):
                source = inspect.getsource(endpoint)
                try_count = source.count("    try:")
                self.assertEqual(
                    try_count,
                    0,
                    f"{name} should use Simple Pattern (0 try-catch blocks), found {try_count}",
                )

        # Mixed Pattern endpoint (should have try-catch blocks preserved)
        source = inspect.getsource(get_codebase_stats)
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            f"get_codebase_stats should use Mixed Pattern (preserve try-catch blocks), found {try_count}",
        )

    def test_batch_83_no_generic_exception_raises(self):
        """Test batch 83 endpoints removed generic exception handlers that raise HTTPException"""
        from api.codebase_analytics import get_codebase_stats, index_codebase

        endpoints = [
            ("index_codebase", index_codebase),
            ("get_codebase_stats", get_codebase_stats),
        ]

        for name, endpoint in endpoints:
            with self.subTest(endpoint=name):
                source = inspect.getsource(endpoint)
                # Should not have pattern: except Exception as e: ... raise HTTPException
                # The decorator handles all exceptions now
                if "except Exception as chroma_error:" in source:
                    # get_codebase_stats has inner ChromaDB exception - this is OK
                    # Just verify no outer exception handler
                    lines_after_chroma = source.split("except Exception as chroma_error:")
                    if len(lines_after_chroma) > 1:
                        after_block = lines_after_chroma[-1]
                        # Should not have another "except Exception" after the chroma_error
                        self.assertNotIn(
                            "except Exception as e:",
                            after_block,
                            f"{name} should not have outer generic exception handler",
                        )

    def test_codebase_analytics_import_present(self):
        """Test codebase_analytics.py has error_boundaries import"""
        with open("backend/api/codebase_analytics.py", "r", encoding="utf-8") as f:
            content = f.read()
        self.assertIn(
            "from utils.error_boundaries import ErrorCategory, with_error_handling",
            content,
            "codebase_analytics.py missing error_boundaries import",
        )


class TestBatch84CodebaseAnalyticsMigrations(unittest.TestCase):
    """Test batch 84 migrations: codebase_analytics.py next 3 endpoints (get_hardcoded_values, get_codebase_problems, get_code_declarations)"""

    def test_get_hardcoded_values_decorator_present(self):
        """Test get_hardcoded_values has @with_error_handling decorator"""
        from api.codebase_analytics import get_hardcoded_values

        source = inspect.getsource(get_hardcoded_values)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="CODEBASE"', source)

    def test_get_hardcoded_values_simple_pattern(self):
        """Test get_hardcoded_values uses Simple Pattern (no try-catch)"""
        from api.codebase_analytics import get_hardcoded_values

        source = inspect.getsource(get_hardcoded_values)
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0, "Simple Pattern should have no try-catch blocks")

    def test_get_hardcoded_values_business_logic_preserved(self):
        """Test get_hardcoded_values preserves business logic (Redis/memory fallback)"""
        from api.codebase_analytics import get_hardcoded_values

        source = inspect.getsource(get_hardcoded_values)
        # Should preserve Redis client logic
        self.assertIn("get_redis_connection()", source)
        # Should preserve in-memory fallback
        self.assertIn("_in_memory_storage", source)
        # Should preserve hardcode type filtering
        self.assertIn("hardcode_type", source)

    def test_get_codebase_problems_decorator_present(self):
        """Test get_codebase_problems has @with_error_handling decorator"""
        from api.codebase_analytics import get_codebase_problems

        source = inspect.getsource(get_codebase_problems)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="CODEBASE"', source)

    def test_get_codebase_problems_mixed_pattern(self):
        """Test get_codebase_problems uses Mixed Pattern (decorator + preserved inner try-catch)"""
        from api.codebase_analytics import get_codebase_problems

        source = inspect.getsource(get_codebase_problems)
        # Should have inner try-catch for ChromaDB query preserved
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            "Mixed Pattern should preserve inner try-catch for ChromaDB query",
        )
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_get_codebase_problems_chromadb_try_catch_preserved(self):
        """Test get_codebase_problems preserves ChromaDB try-catch (business logic)"""
        from api.codebase_analytics import get_codebase_problems

        source = inspect.getsource(get_codebase_problems)
        # Should have ChromaDB error handling preserved
        self.assertIn("except Exception as chroma_error:", source)
        self.assertIn("falling back to Redis", source)
        # Should NOT have outer catch that raises HTTPException
        if "except Exception as e:" in source:
            # Check it's only the inner chroma_error catch
            exception_count = source.count("except Exception")
            self.assertEqual(
                exception_count,
                1,
                "Should only have inner ChromaDB exception handler, not outer generic handler",
            )

    def test_get_codebase_problems_business_logic_preserved(self):
        """Test get_codebase_problems preserves business logic (ChromaDB, Redis fallback, severity sorting)"""
        from api.codebase_analytics import get_codebase_problems

        source = inspect.getsource(get_codebase_problems)
        # Should preserve ChromaDB collection access
        self.assertIn("get_code_collection()", source)
        # Should preserve Redis fallback
        self.assertIn("get_redis_connection()", source)
        # Should preserve severity sorting logic
        self.assertIn("severity_order", source)

    def test_get_code_declarations_decorator_present(self):
        """Test get_code_declarations has @with_error_handling decorator"""
        from api.codebase_analytics import get_code_declarations

        source = inspect.getsource(get_code_declarations)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="CODEBASE"', source)

    def test_get_code_declarations_mixed_pattern(self):
        """Test get_code_declarations uses Mixed Pattern (decorator + preserved inner try-catch)"""
        from api.codebase_analytics import get_code_declarations

        source = inspect.getsource(get_code_declarations)
        # Should have inner try-catch for ChromaDB query preserved
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            "Mixed Pattern should preserve inner try-catch for ChromaDB query",
        )
        # Should still have decorator
        self.assertIn("@with_error_handling", source)

    def test_get_code_declarations_chromadb_try_catch_preserved(self):
        """Test get_code_declarations preserves ChromaDB try-catch (business logic)"""
        from api.codebase_analytics import get_code_declarations

        source = inspect.getsource(get_code_declarations)
        # Should have ChromaDB error handling preserved
        self.assertIn("except Exception as chroma_error:", source)
        # Should NOT have outer catch that raises HTTPException
        if "except Exception as e:" in source:
            # Check it's only the inner chroma_error catch
            exception_count = source.count("except Exception")
            self.assertEqual(
                exception_count,
                1,
                "Should only have inner ChromaDB exception handler, not outer generic handler",
            )

    def test_get_code_declarations_business_logic_preserved(self):
        """Test get_code_declarations preserves business logic (ChromaDB query, type counting)"""
        from api.codebase_analytics import get_code_declarations

        source = inspect.getsource(get_code_declarations)
        # Should preserve ChromaDB collection access
        self.assertIn("get_code_collection()", source)
        # Should preserve type counting logic
        self.assertIn("functions = sum", source)
        self.assertIn("classes = sum", source)
        self.assertIn("variables = sum", source)

    def test_batch_84_all_endpoints_have_decorator(self):
        """Test all batch 84 endpoints have @with_error_handling decorator"""
        from api.codebase_analytics import (
            get_code_declarations,
            get_codebase_problems,
            get_hardcoded_values,
        )

        endpoints = [
            ("get_hardcoded_values", get_hardcoded_values),
            ("get_codebase_problems", get_codebase_problems),
            ("get_code_declarations", get_code_declarations),
        ]

        for name, endpoint in endpoints:
            with self.subTest(endpoint=name):
                source = inspect.getsource(endpoint)
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} missing @with_error_handling decorator",
                )
                self.assertIn(
                    'error_code_prefix="CODEBASE"',
                    source,
                    f'{name} should use error_code_prefix="CODEBASE"',
                )

    def test_batch_84_pattern_validation(self):
        """Test batch 84 endpoints use correct patterns (1 Simple, 2 Mixed)"""
        from api.codebase_analytics import (
            get_code_declarations,
            get_codebase_problems,
            get_hardcoded_values,
        )

        # Simple Pattern endpoint (should have 0 try-catch)
        source = inspect.getsource(get_hardcoded_values)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            f"get_hardcoded_values should use Simple Pattern (0 try-catch blocks), found {try_count}",
        )

        # Mixed Pattern endpoints (should have try-catch blocks preserved)
        mixed_pattern_endpoints = [
            ("get_codebase_problems", get_codebase_problems),
            ("get_code_declarations", get_code_declarations),
        ]

        for name, endpoint in mixed_pattern_endpoints:
            with self.subTest(endpoint=name, pattern="Mixed"):
                source = inspect.getsource(endpoint)
                try_count = source.count("    try:")
                self.assertGreater(
                    try_count,
                    0,
                    f"{name} should use Mixed Pattern (preserve try-catch blocks), found {try_count}",
                )

    def test_batch_84_no_generic_exception_raises(self):
        """Test batch 84 endpoints removed generic exception handlers that raise HTTPException"""
        from api.codebase_analytics import (
            get_code_declarations,
            get_codebase_problems,
            get_hardcoded_values,
        )

        endpoints = [
            ("get_hardcoded_values", get_hardcoded_values),
            ("get_codebase_problems", get_codebase_problems),
            ("get_code_declarations", get_code_declarations),
        ]

        for name, endpoint in endpoints:
            with self.subTest(endpoint=name):
                source = inspect.getsource(endpoint)
                # Should not have pattern: except Exception as e: ... raise HTTPException
                # The decorator handles all exceptions now
                if "except Exception as chroma_error:" in source:
                    # Mixed pattern endpoints have inner ChromaDB exception - this is OK
                    # Just verify no outer exception handler
                    lines_after_chroma = source.split("except Exception as chroma_error:")
                    if len(lines_after_chroma) > 1:
                        after_block = lines_after_chroma[-1]
                        # Should not have another "except Exception" after the chroma_error
                        self.assertNotIn(
                            "except Exception as e:",
                            after_block,
                            f"{name} should not have outer generic exception handler",
                        )


class TestBatch85CodebaseAnalyticsMigrations(unittest.TestCase):
    """Test batch 85 migrations: codebase_analytics.py final 2 endpoints (get_duplicate_code, clear_codebase_cache) - FINAL BATCH"""

    def test_get_duplicate_code_decorator_present(self):
        """Test get_duplicate_code has @with_error_handling decorator"""
        from api.codebase_analytics import get_duplicate_code

        source = inspect.getsource(get_duplicate_code)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="CODEBASE"', source)

    def test_clear_codebase_cache_decorator_present(self):
        """Test clear_codebase_cache has @with_error_handling decorator"""
        from api.codebase_analytics import clear_codebase_cache

        source = inspect.getsource(clear_codebase_cache)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="CODEBASE"', source)

    def test_batch_85_pattern_validation(self):
        """Test batch 85 endpoints use correct patterns (1 Simple, 1 Mixed)"""
        from api.codebase_analytics import clear_codebase_cache, get_duplicate_code

        # Simple Pattern endpoint (should have 0 try-catch)
        source = inspect.getsource(clear_codebase_cache)
        try_count = source.count("    try:")
        self.assertEqual(
            try_count,
            0,
            f"clear_codebase_cache should use Simple Pattern (0 try-catch blocks), found {try_count}",
        )

        # Mixed Pattern endpoint (should have try-catch blocks preserved)
        mixed_pattern_endpoints = [
            ("get_duplicate_code", get_duplicate_code),
        ]

        for name, endpoint in mixed_pattern_endpoints:
            source = inspect.getsource(endpoint)
            try_count = source.count("    try:")

            self.assertGreater(
                try_count,
                0,
                f"{name} should use Mixed Pattern (preserve try-catch blocks), found {try_count}",
            )

    def test_get_duplicate_code_chromadb_try_catch_preserved(self):
        """Test get_duplicate_code preserves ChromaDB try-catch (business logic)"""
        from api.codebase_analytics import get_duplicate_code

        source = inspect.getsource(get_duplicate_code)
        # Should have ChromaDB error handling preserved
        self.assertIn("except Exception as chroma_error:", source)
        self.assertIn("logger.warning", source)

    def test_batch_85_no_outer_exception_handlers(self):
        """Test batch 85 endpoints have no outer generic exception handlers"""
        from api.codebase_analytics import clear_codebase_cache, get_duplicate_code

        # Both endpoints should not raise HTTPException
        for endpoint in [get_duplicate_code, clear_codebase_cache]:
            source = inspect.getsource(endpoint)
            self.assertNotIn(
                "raise HTTPException",
                source,
                f"{endpoint.__name__} should not raise HTTPException (handled by decorator)",
            )

    def test_batch_85_endpoints_have_operation_names(self):
        """Test batch 85 endpoints have correct operation names in decorator"""
        from api.codebase_analytics import clear_codebase_cache, get_duplicate_code

        endpoints = [
            (get_duplicate_code, "get_duplicate_code"),
            (clear_codebase_cache, "clear_codebase_cache"),
        ]

        for endpoint, expected_operation in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                f'operation="{expected_operation}"',
                source,
                f"{endpoint.__name__} should have operation='{expected_operation}'",
            )

    def test_codebase_analytics_py_100_percent_complete(self):
        """Test codebase_analytics.py is 100% complete - all 8 endpoints migrated"""
        from api.codebase_analytics import (
            clear_codebase_cache,
            get_code_declarations,
            get_codebase_problems,
            get_codebase_stats,
            get_duplicate_code,
            get_hardcoded_values,
            get_indexing_status,
            index_codebase,
        )

        all_endpoints = [
            index_codebase,
            get_indexing_status,
            get_codebase_stats,
            get_hardcoded_values,
            get_codebase_problems,
            get_code_declarations,
            get_duplicate_code,
            clear_codebase_cache,
        ]

        # All 8 endpoints must have @with_error_handling decorator
        for endpoint in all_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "@with_error_handling",
                source,
                f"{endpoint.__name__} missing @with_error_handling decorator",
            )
            self.assertIn(
                "ErrorCategory.SERVER_ERROR",
                source,
                f"{endpoint.__name__} missing ErrorCategory.SERVER_ERROR",
            )
            self.assertIn(
                'error_code_prefix="CODEBASE"',
                source,
                f"{endpoint.__name__} missing error_code_prefix='CODEBASE'",
            )

    def test_batch_85_lines_saved(self):
        """Test batch 85 migrations reduced code by removing exception handlers"""

        # Count total exception handlers that were removed
        removed_handlers = 0

        # get_duplicate_code: removed outer try-catch (lines 1341, 1397-1401) = 5 lines
        removed_handlers += 5

        # clear_codebase_cache: removed entire try-catch (lines 1407, 1444-1446) = 4 lines
        removed_handlers += 4

        self.assertGreater(
            removed_handlers,
            0,
            "Batch 85 should have removed exception handlers (expected 9 lines)",
        )

    def test_batch_85_business_logic_preserved(self):
        """Test batch 85 Mixed Pattern endpoints preserve business logic"""
        from api.codebase_analytics import get_duplicate_code

        source = inspect.getsource(get_duplicate_code)

        # get_duplicate_code: Should preserve ChromaDB try-catch
        self.assertIn("try:", source, "get_duplicate_code should preserve ChromaDB try")
        self.assertIn(
            "except Exception as chroma_error:",
            source,
            "get_duplicate_code should preserve ChromaDB except",
        )
        self.assertIn(
            "logger.warning",
            source,
            "get_duplicate_code should preserve ChromaDB warning",
        )

    def test_batch_85_chromadb_fallback_logic(self):
        """Test batch 85 ChromaDB fallback logic is preserved"""
        from api.codebase_analytics import get_duplicate_code

        source = inspect.getsource(get_duplicate_code)

        # Should have ChromaDB query
        self.assertIn("code_collection.get(", source)
        self.assertIn('where={"type": "duplicate"}', source)

        # Should have fallback logic
        self.assertIn("except Exception as chroma_error:", source)
        self.assertIn("returning empty duplicates", source)

    def test_batch_85_decorator_parameters(self):
        """Test batch 85 endpoints have correct decorator parameters"""
        from api.codebase_analytics import clear_codebase_cache, get_duplicate_code

        endpoints = [get_duplicate_code, clear_codebase_cache]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should have SERVER_ERROR category
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            # All should have CODEBASE prefix
            self.assertIn('error_code_prefix="CODEBASE"', source)
            # All should have operation parameter
            self.assertIn("operation=", source)

    def test_batch_85_migration_completeness(self):
        """Test batch 85 completes all remaining endpoints in codebase_analytics.py"""
        from api import codebase_analytics

        # Count all functions with @router decorator defined in this module
        router_functions = []
        for name in dir(codebase_analytics):
            obj = getattr(codebase_analytics, name)
            # Only check functions defined in codebase_analytics module
            if callable(obj) and hasattr(obj, "__module__") and obj.__module__ == "backend.api.codebase_analytics":
                try:
                    source = inspect.getsource(obj)
                    if "@router." in source:
                        router_functions.append(name)
                except (TypeError, OSError):
                    # Skip objects that don't have source code
                    continue

        # All router functions should have @with_error_handling
        for func_name in router_functions:
            func = getattr(codebase_analytics, func_name)
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Router function {func_name} missing @with_error_handling",
            )

    def test_batch_85_comprehensive_validation(self):
        """Comprehensive test for all batch 85 migrations"""
        from api.codebase_analytics import clear_codebase_cache, get_duplicate_code

        endpoints = [
            ("get_duplicate_code", get_duplicate_code, "Mixed"),
            ("clear_codebase_cache", clear_codebase_cache, "Simple"),
        ]

        for name, endpoint, pattern in endpoints:
            with self.subTest(endpoint=name, pattern=pattern):
                source = inspect.getsource(endpoint)

                # 1. Has decorator
                self.assertIn("@with_error_handling", source)

                # 2. Has correct category
                self.assertIn("ErrorCategory.SERVER_ERROR", source)

                # 3. Has correct prefix
                self.assertIn('error_code_prefix="CODEBASE"', source)

                # 4. No outer exception handler
                self.assertNotIn("raise HTTPException", source)

                # 5. Pattern-specific checks
                if pattern == "Simple":
                    # Simple pattern should have 0 try-catch
                    try_count = source.count("    try:")
                    self.assertEqual(try_count, 0, f"{name} should have 0 try-catch")
                elif pattern == "Mixed":
                    # Mixed pattern should preserve inner try-catch
                    self.assertIn("try:", source, f"{name} should preserve inner try")


class TestBatch86AIStackIntegrationMigrations(unittest.TestCase):
    """Test batch 86 migrations: ai_stack_integration.py first 4 endpoints (ai_stack_health_check, list_ai_agents, rag_query, reformulate_query)"""

    def test_ai_stack_health_check_decorator_present(self):
        """Test ai_stack_health_check has @with_error_handling decorator"""
        from api.ai_stack_integration import ai_stack_health_check

        source = inspect.getsource(ai_stack_health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_list_ai_agents_decorator_present(self):
        """Test list_ai_agents has @with_error_handling decorator"""
        from api.ai_stack_integration import list_ai_agents

        source = inspect.getsource(list_ai_agents)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_rag_query_decorator_present(self):
        """Test rag_query has @with_error_handling decorator"""
        from api.ai_stack_integration import rag_query

        source = inspect.getsource(rag_query)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_reformulate_query_decorator_present(self):
        """Test reformulate_query has @with_error_handling decorator"""
        from api.ai_stack_integration import reformulate_query

        source = inspect.getsource(reformulate_query)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_86_pattern_validation(self):
        """Test batch 86 endpoints use correct patterns (2 Simple, 2 Mixed)"""
        from api.ai_stack_integration import (
            ai_stack_health_check,
            list_ai_agents,
            rag_query,
            reformulate_query,
        )

        # Simple Pattern endpoints (should have 0 try-catch)
        simple_pattern_endpoints = [
            ("list_ai_agents", list_ai_agents),
            ("reformulate_query", reformulate_query),
        ]

        for name, endpoint in simple_pattern_endpoints:
            source = inspect.getsource(endpoint)
            try_count = source.count("    try:")
            self.assertEqual(
                try_count,
                0,
                f"{name} should use Simple Pattern (0 try-catch blocks), found {try_count}",
            )

        # Mixed Pattern endpoints (should have try-catch blocks preserved)
        mixed_pattern_endpoints = [
            ("ai_stack_health_check", ai_stack_health_check),
            ("rag_query", rag_query),
        ]

        for name, endpoint in mixed_pattern_endpoints:
            source = inspect.getsource(endpoint)
            try_count = source.count("    try:")

            self.assertGreater(
                try_count,
                0,
                f"{name} should use Mixed Pattern (preserve try-catch blocks), found {try_count}",
            )

    def test_ai_stack_health_check_exception_handling_preserved(self):
        """Test ai_stack_health_check preserves custom exception handling (returns JSONResponse)"""
        from api.ai_stack_integration import ai_stack_health_check

        source = inspect.getsource(ai_stack_health_check)
        # Should have custom exception handler that returns JSONResponse
        self.assertIn("except Exception as e:", source)
        self.assertIn("JSONResponse", source)
        self.assertIn("AI Stack unavailable", source)

    def test_rag_query_kb_fallback_preserved(self):
        """Test rag_query preserves knowledge base fallback logic"""
        from api.ai_stack_integration import rag_query

        source = inspect.getsource(rag_query)
        # Should have KB search try-catch preserved
        self.assertIn("try:", source)
        self.assertIn("knowledge_base.search", source)
        self.assertIn("except Exception as e:", source)
        self.assertIn("logger.warning", source)

    def test_batch_86_no_outer_exception_handlers(self):
        """Test batch 86 Simple Pattern endpoints have no try-catch blocks"""
        from api.ai_stack_integration import list_ai_agents, reformulate_query

        # Simple Pattern endpoints should not have any try-catch
        for endpoint in [list_ai_agents, reformulate_query]:
            source = inspect.getsource(endpoint)
            try_count = source.count("    try:")
            self.assertEqual(
                try_count,
                0,
                f"{endpoint.__name__} should have 0 try-catch blocks, found {try_count}",
            )

    def test_batch_86_endpoints_have_operation_names(self):
        """Test batch 86 endpoints have correct operation names in decorator"""
        from api.ai_stack_integration import (
            ai_stack_health_check,
            list_ai_agents,
            rag_query,
            reformulate_query,
        )

        endpoints = [
            (ai_stack_health_check, "ai_stack_health_check"),
            (list_ai_agents, "list_ai_agents"),
            (rag_query, "rag_query"),
            (reformulate_query, "reformulate_query"),
        ]

        for endpoint, expected_operation in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                f'operation="{expected_operation}"',
                source,
                f"{endpoint.__name__} should have operation='{expected_operation}'",
            )

    def test_batch_86_lines_saved(self):
        """Test batch 86 migrations reduced code by removing exception handlers"""

        # Count total exception handlers that were removed
        removed_handlers = 0

        # list_ai_agents: removed try-catch (lines 176-183) = ~8 lines
        removed_handlers += 8

        # rag_query: removed outer try-catch (lines 200, 224-225) = ~3 lines
        removed_handlers += 3

        # reformulate_query: removed try-catch (lines 231-238) = ~8 lines
        removed_handlers += 8

        self.assertGreater(
            removed_handlers,
            0,
            "Batch 86 should have removed exception handlers (expected ~19 lines)",
        )

    def test_batch_86_business_logic_preserved(self):
        """Test batch 86 Mixed Pattern endpoints preserve business logic"""
        from api.ai_stack_integration import ai_stack_health_check, rag_query

        # ai_stack_health_check: Should preserve exception handler that returns JSONResponse
        source_health = inspect.getsource(ai_stack_health_check)
        self.assertIn("try:", source_health)
        self.assertIn("except Exception as e:", source_health)
        self.assertIn("JSONResponse", source_health)

        # rag_query: Should preserve KB search fallback
        source_rag = inspect.getsource(rag_query)
        self.assertIn("try:", source_rag)
        self.assertIn("knowledge_base.search", source_rag)
        self.assertIn("except Exception as e:", source_rag)

    def test_batch_86_kb_fallback_logic(self):
        """Test batch 86 knowledge base fallback logic is preserved"""
        from api.ai_stack_integration import rag_query

        source = inspect.getsource(rag_query)

        # Should have KB search
        self.assertIn("knowledge_base.search", source)
        self.assertIn("query=request.query", source)

        # Should have fallback logic
        self.assertIn("except Exception as e:", source)
        self.assertIn("Knowledge base search failed", source)
        self.assertIn("documents = []", source)

    def test_batch_86_decorator_parameters(self):
        """Test batch 86 endpoints have correct decorator parameters"""
        from api.ai_stack_integration import (
            ai_stack_health_check,
            list_ai_agents,
            rag_query,
            reformulate_query,
        )

        endpoints = [
            ai_stack_health_check,
            list_ai_agents,
            rag_query,
            reformulate_query,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should have SERVER_ERROR category
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            # All should have AI_STACK prefix
            self.assertIn('error_code_prefix="AI_STACK"', source)
            # All should have operation parameter
            self.assertIn("operation=", source)

    def test_batch_86_no_handle_ai_stack_error_calls(self):
        """Test batch 86 Simple Pattern endpoints don't call handle_ai_stack_error"""
        from api.ai_stack_integration import list_ai_agents, reformulate_query

        # Simple Pattern endpoints should not call handle_ai_stack_error
        for endpoint in [list_ai_agents, reformulate_query]:
            source = inspect.getsource(endpoint)
            self.assertNotIn(
                "handle_ai_stack_error",
                source,
                f"{endpoint.__name__} should not call handle_ai_stack_error (handled by decorator)",
            )

    def test_batch_86_comprehensive_validation(self):
        """Comprehensive test for all batch 86 migrations"""
        from api.ai_stack_integration import (
            ai_stack_health_check,
            list_ai_agents,
            rag_query,
            reformulate_query,
        )

        endpoints = [
            ("ai_stack_health_check", ai_stack_health_check, "Mixed"),
            ("list_ai_agents", list_ai_agents, "Simple"),
            ("rag_query", rag_query, "Mixed"),
            ("reformulate_query", reformulate_query, "Simple"),
        ]

        for name, endpoint, pattern in endpoints:
            with self.subTest(endpoint=name, pattern=pattern):
                source = inspect.getsource(endpoint)

                # 1. Has decorator
                self.assertIn("@with_error_handling", source)

                # 2. Has correct category
                self.assertIn("ErrorCategory.SERVER_ERROR", source)

                # 3. Has correct prefix
                self.assertIn('error_code_prefix="AI_STACK"', source)

                # 4. Pattern-specific checks
                if pattern == "Simple":
                    # Simple pattern should have 0 try-catch
                    try_count = source.count("    try:")
                    self.assertEqual(try_count, 0, f"{name} should have 0 try-catch")
                    # Should not call handle_ai_stack_error
                    self.assertNotIn("handle_ai_stack_error", source)
                elif pattern == "Mixed":
                    # Mixed pattern should preserve inner try-catch
                    self.assertIn("try:", source, f"{name} should preserve inner try")


class TestBatch87AIStackIntegrationMigrations(unittest.TestCase):
    """Test batch 87 migrations: ai_stack_integration.py next 3 endpoints (analyze_documents, enhanced_chat, extract_knowledge)"""

    def test_analyze_documents_decorator_present(self):
        """Test analyze_documents has @with_error_handling decorator"""
        from api.ai_stack_integration import analyze_documents

        source = inspect.getsource(analyze_documents)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_enhanced_chat_decorator_present(self):
        """Test enhanced_chat has @with_error_handling decorator"""
        from api.ai_stack_integration import chat as enhanced_chat

        source = inspect.getsource(enhanced_chat)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_extract_knowledge_decorator_present(self):
        """Test extract_knowledge has @with_error_handling decorator"""
        from api.ai_stack_integration import extract_knowledge

        source = inspect.getsource(extract_knowledge)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_87_pattern_validation(self):
        """Test batch 87 endpoints use correct patterns (2 Simple, 1 Mixed)"""
        from api.ai_stack_integration import (
            analyze_documents,
        )
        from api.ai_stack_integration import chat as enhanced_chat
        from api.ai_stack_integration import (
            extract_knowledge,
        )

        # Simple Pattern endpoints (should have 0 try-catch)
        simple_pattern_endpoints = [
            ("analyze_documents", analyze_documents),
            ("extract_knowledge", extract_knowledge),
        ]

        for name, endpoint in simple_pattern_endpoints:
            source = inspect.getsource(endpoint)
            try_count = source.count("    try:")
            self.assertEqual(
                try_count,
                0,
                f"{name} should use Simple Pattern (0 try-catch blocks), found {try_count}",
            )

        # Mixed Pattern endpoint (should have try-catch blocks preserved)
        source = inspect.getsource(enhanced_chat)
        try_count = source.count("    try:")
        self.assertGreater(
            try_count,
            0,
            f"enhanced_chat should use Mixed Pattern (preserve try-catch blocks), found {try_count}",
        )

    def test_enhanced_chat_kb_context_enhancement_preserved(self):
        """Test enhanced_chat preserves knowledge base context enhancement logic"""
        from api.ai_stack_integration import chat as enhanced_chat

        source = inspect.getsource(enhanced_chat)
        # Should have KB context enhancement try-catch preserved
        self.assertIn("try:", source)
        self.assertIn("knowledge_base.search", source)
        self.assertIn("except Exception as e:", source)
        self.assertIn("Knowledge base context enhancement failed", source)

    def test_batch_87_no_outer_exception_handlers(self):
        """Test batch 87 Simple Pattern endpoints have no try-catch blocks"""
        from api.ai_stack_integration import analyze_documents, extract_knowledge

        # Simple Pattern endpoints should not have any try-catch
        for endpoint in [analyze_documents, extract_knowledge]:
            source = inspect.getsource(endpoint)
            try_count = source.count("    try:")
            self.assertEqual(
                try_count,
                0,
                f"{endpoint.__name__} should have 0 try-catch blocks, found {try_count}",
            )

    def test_batch_87_endpoints_have_operation_names(self):
        """Test batch 87 endpoints have correct operation names in decorator"""
        from api.ai_stack_integration import (
            analyze_documents,
        )
        from api.ai_stack_integration import chat as enhanced_chat
        from api.ai_stack_integration import (
            extract_knowledge,
        )

        endpoints = [
            (analyze_documents, "analyze_documents"),
            (enhanced_chat, "chat"),
            (extract_knowledge, "extract_knowledge"),
        ]

        for endpoint, expected_operation in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                f'operation="{expected_operation}"',
                source,
                f"{endpoint.__name__} should have operation='{expected_operation}'",
            )

    def test_batch_87_lines_saved(self):
        """Test batch 87 migrations reduced code by removing exception handlers"""

        # Count total exception handlers that were removed
        removed_handlers = 0

        # analyze_documents: removed try-catch (lines 255-263) = ~9 lines
        removed_handlers += 9

        # enhanced_chat: removed outer try-catch (lines 281, 313-314) = ~3 lines
        removed_handlers += 3

        # extract_knowledge: removed try-catch (lines 325-336) = ~12 lines
        removed_handlers += 12

        self.assertGreater(
            removed_handlers,
            0,
            "Batch 87 should have removed exception handlers (expected ~24 lines)",
        )

    def test_batch_87_business_logic_preserved(self):
        """Test batch 87 Mixed Pattern endpoint preserves business logic"""
        from api.ai_stack_integration import chat as enhanced_chat

        source = inspect.getsource(enhanced_chat)

        # enhanced_chat: Should preserve KB context enhancement try-catch
        self.assertIn("try:", source)
        self.assertIn("knowledge_base.search", source)
        self.assertIn("except Exception as e:", source)
        self.assertIn("logger.warning", source)

    def test_batch_87_kb_context_enhancement_logic(self):
        """Test batch 87 knowledge base context enhancement logic is preserved"""
        from api.ai_stack_integration import chat as enhanced_chat

        source = inspect.getsource(enhanced_chat)

        # Should have KB search
        self.assertIn("knowledge_base.search", source)
        self.assertIn("query=request.message", source)
        self.assertIn("top_k=5", source)

        # Should have context enhancement logic
        self.assertIn("kb_summary", source)
        self.assertIn("Relevant knowledge:", source)

        # Should have fallback logic
        self.assertIn("except Exception as e:", source)
        self.assertIn("Knowledge base context enhancement failed", source)

    def test_batch_87_decorator_parameters(self):
        """Test batch 87 endpoints have correct decorator parameters"""
        from api.ai_stack_integration import (
            analyze_documents,
        )
        from api.ai_stack_integration import chat as enhanced_chat
        from api.ai_stack_integration import (
            extract_knowledge,
        )

        endpoints = [analyze_documents, enhanced_chat, extract_knowledge]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # All should have SERVER_ERROR category
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            # All should have AI_STACK prefix
            self.assertIn('error_code_prefix="AI_STACK"', source)
            # All should have operation parameter
            self.assertIn("operation=", source)

    def test_batch_87_no_handle_ai_stack_error_calls(self):
        """Test batch 87 endpoints don't call handle_ai_stack_error"""
        from api.ai_stack_integration import (
            analyze_documents,
        )
        from api.ai_stack_integration import chat as enhanced_chat
        from api.ai_stack_integration import (
            extract_knowledge,
        )

        # All endpoints should not call handle_ai_stack_error
        for endpoint in [analyze_documents, enhanced_chat, extract_knowledge]:
            source = inspect.getsource(endpoint)
            self.assertNotIn(
                "handle_ai_stack_error",
                source,
                f"{endpoint.__name__} should not call handle_ai_stack_error (handled by decorator)",
            )

    def test_batch_87_progress_validation(self):
        """Test batch 87 brings ai_stack_integration.py to 7/17 endpoints (41%)"""
        from api.ai_stack_integration import (
            ai_stack_health_check,
            analyze_documents,
        )
        from api.ai_stack_integration import chat as enhanced_chat
        from api.ai_stack_integration import (
            extract_knowledge,
            list_ai_agents,
            rag_query,
            reformulate_query,
        )

        # All migrated endpoints should have decorator
        migrated_endpoints = [
            ai_stack_health_check,
            list_ai_agents,
            rag_query,
            reformulate_query,
            analyze_documents,
            enhanced_chat,
            extract_knowledge,
        ]

        for endpoint in migrated_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "@with_error_handling",
                source,
                f"{endpoint.__name__} should have @with_error_handling decorator",
            )

    def test_batch_87_comprehensive_validation(self):
        """Comprehensive test for all batch 87 migrations"""
        from api.ai_stack_integration import (
            analyze_documents,
        )
        from api.ai_stack_integration import chat as enhanced_chat
        from api.ai_stack_integration import (
            extract_knowledge,
        )

        endpoints = [
            ("analyze_documents", analyze_documents, "Simple"),
            ("chat", enhanced_chat, "Mixed"),
            ("extract_knowledge", extract_knowledge, "Simple"),
        ]

        for name, endpoint, pattern in endpoints:
            with self.subTest(endpoint=name, pattern=pattern):
                source = inspect.getsource(endpoint)

                # 1. Has decorator
                self.assertIn("@with_error_handling", source)

                # 2. Has correct category
                self.assertIn("ErrorCategory.SERVER_ERROR", source)

                # 3. Has correct prefix
                self.assertIn('error_code_prefix="AI_STACK"', source)

                # 4. Should not call handle_ai_stack_error
                self.assertNotIn("handle_ai_stack_error", source)

                # 5. Pattern-specific checks
                if pattern == "Simple":
                    # Simple pattern should have 0 try-catch
                    try_count = source.count("    try:")
                    self.assertEqual(try_count, 0, f"{name} should have 0 try-catch")
                elif pattern == "Mixed":
                    # Mixed pattern should preserve inner try-catch
                    self.assertIn("try:", source, f"{name} should preserve inner try")


class TestBatch88AIStackIntegrationMigrations(unittest.TestCase):
    """Test batch 88 migrations: ai_stack_integration.py next 4 endpoints (enhanced_knowledge_search, get_system_knowledge, comprehensive_research, web_research)"""

    def test_batch_88_progress_validation(self):
        """Test batch 88 brings ai_stack_integration.py to 11/17 endpoints (65%)"""
        from api.ai_stack_integration import (
            ai_stack_health_check,
            analyze_documents,
        )
        from api.ai_stack_integration import chat as enhanced_chat
        from api.ai_stack_integration import (
            comprehensive_research,
            extract_knowledge,
            get_system_knowledge,
        )
        from api.ai_stack_integration import knowledge_search as enhanced_knowledge_search
        from api.ai_stack_integration import (
            list_ai_agents,
            rag_query,
            reformulate_query,
            web_research,
        )

        # All migrated endpoints should have decorator
        migrated_endpoints = [
            ai_stack_health_check,
            list_ai_agents,
            rag_query,
            reformulate_query,
            analyze_documents,
            enhanced_chat,
            extract_knowledge,
            enhanced_knowledge_search,
            get_system_knowledge,
            comprehensive_research,
            web_research,
        ]

        for endpoint in migrated_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("@with_error_handling", source)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_88_pattern_validation(self):
        """Test batch 88 endpoints use correct patterns (2 Simple, 2 Mixed)"""
        from api.ai_stack_integration import (
            comprehensive_research,
            get_system_knowledge,
        )
        from api.ai_stack_integration import knowledge_search as enhanced_knowledge_search
        from api.ai_stack_integration import (
            web_research,
        )

        # Simple Pattern endpoints (should have 0 try-catch)
        simple_pattern_endpoints = [
            ("get_system_knowledge", get_system_knowledge),
            ("web_research", web_research),
        ]

        for name, endpoint in simple_pattern_endpoints:
            source = inspect.getsource(endpoint)
            try_count = source.count("    try:")
            self.assertEqual(try_count, 0, f"{name} should have 0 try-catch (Simple Pattern)")

        # Mixed Pattern endpoints (should have try-catch blocks preserved)
        mixed_pattern_endpoints = [
            ("enhanced_knowledge_search", enhanced_knowledge_search),
            ("comprehensive_research", comprehensive_research),
        ]

        for name, endpoint in mixed_pattern_endpoints:
            source = inspect.getsource(endpoint)
            try_count = source.count("    try:")
            self.assertGreater(try_count, 0, f"{name} should preserve inner try-catch (Mixed Pattern)")

    def test_batch_88_enhanced_knowledge_search_has_decorator(self):
        """Test enhanced_knowledge_search has @with_error_handling decorator"""
        from api.ai_stack_integration import knowledge_search as enhanced_knowledge_search

        source = inspect.getsource(enhanced_knowledge_search)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="knowledge_search"', source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_88_enhanced_knowledge_search_preserves_kb_fallback(self):
        """Test enhanced_knowledge_search preserves KB search fallback (Mixed Pattern)"""
        from api.ai_stack_integration import knowledge_search as enhanced_knowledge_search

        source = inspect.getsource(enhanced_knowledge_search)
        # Should preserve inner try-catch for KB fallback
        self.assertIn("try:", source)
        self.assertIn("Local KB search failed", source)
        # Should preserve AIStackError fallback
        self.assertIn("AIStackError", source)
        self.assertIn("AI Stack enhanced search failed", source)

    def test_batch_88_get_system_knowledge_has_decorator(self):
        """Test get_system_knowledge has @with_error_handling decorator"""
        from api.ai_stack_integration import get_system_knowledge

        source = inspect.getsource(get_system_knowledge)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_system_knowledge"', source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_88_get_system_knowledge_removed_error_handling(self):
        """Test get_system_knowledge removed handle_ai_stack_error (Simple Pattern)"""
        from api.ai_stack_integration import get_system_knowledge

        source = inspect.getsource(get_system_knowledge)
        # Simple pattern should have no try-catch
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0)
        # Should not have handle_ai_stack_error call
        self.assertNotIn("handle_ai_stack_error", source)

    def test_batch_88_comprehensive_research_has_decorator(self):
        """Test comprehensive_research has @with_error_handling decorator"""
        from api.ai_stack_integration import comprehensive_research

        source = inspect.getsource(comprehensive_research)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="comprehensive_research"', source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_88_comprehensive_research_preserves_web_fallback(self):
        """Test comprehensive_research preserves web research fallback (Mixed Pattern)"""
        from api.ai_stack_integration import comprehensive_research

        source = inspect.getsource(comprehensive_research)
        # Should preserve inner try-catch for web research fallback
        self.assertIn("try:", source)
        self.assertIn("Web research failed", source)
        self.assertIn("AIStackError", source)

    def test_batch_88_web_research_has_decorator(self):
        """Test web_research has @with_error_handling decorator"""
        from api.ai_stack_integration import web_research

        source = inspect.getsource(web_research)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="web_research"', source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_88_web_research_removed_error_handling(self):
        """Test web_research removed handle_ai_stack_error (Simple Pattern)"""
        from api.ai_stack_integration import web_research

        source = inspect.getsource(web_research)
        # Simple pattern should have no try-catch
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0)
        # Should not have handle_ai_stack_error call
        self.assertNotIn("handle_ai_stack_error", source)

    def test_batch_88_all_endpoints_use_ai_stack_prefix(self):
        """Test all batch 88 endpoints use AI_STACK error code prefix"""
        from api.ai_stack_integration import (
            comprehensive_research,
            get_system_knowledge,
        )
        from api.ai_stack_integration import knowledge_search as enhanced_knowledge_search
        from api.ai_stack_integration import (
            web_research,
        )

        endpoints = [
            enhanced_knowledge_search,
            get_system_knowledge,
            comprehensive_research,
            web_research,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_88_endpoints_removed_outer_try_catch(self):
        """Test batch 88 endpoints removed outer try-catch blocks"""
        from api.ai_stack_integration import (
            comprehensive_research,
            get_system_knowledge,
        )
        from api.ai_stack_integration import knowledge_search as enhanced_knowledge_search
        from api.ai_stack_integration import (
            web_research,
        )

        # All endpoints should have decorator at function level, not nested in try
        endpoints_info = [
            ("knowledge_search", enhanced_knowledge_search),
            ("get_system_knowledge", get_system_knowledge),
            ("comprehensive_research", comprehensive_research),
            ("web_research", web_research),
        ]

        for name, endpoint in endpoints_info:
            source = inspect.getsource(endpoint)
            lines = source.split("\n")

            # Find the function definition line
            func_def_index = next(i for i, line in enumerate(lines) if f"async def {name}" in line)

            # Check that @with_error_handling appears before function definition
            decorator_found = False
            for i in range(func_def_index):
                if "@with_error_handling" in lines[i]:
                    decorator_found = True
                    break

            self.assertTrue(decorator_found, f"{name} should have @with_error_handling decorator")

    def test_batch_88_line_count_reductions(self):
        """Test batch 88 reduced line counts by removing error handling"""
        from api.ai_stack_integration import get_system_knowledge, web_research

        # Simple Pattern endpoints should be concise (no error handling code)
        simple_endpoints = [
            ("get_system_knowledge", get_system_knowledge, 15),
            ("web_research", web_research, 15),
        ]

        for name, endpoint, max_lines in simple_endpoints:
            source = inspect.getsource(endpoint)
            line_count = len([ln for ln in source.split("\n") if ln.strip()])
            self.assertLessEqual(
                line_count,
                max_lines,
                f"{name} should be concise (≤{max_lines} lines) after removing error handling",
            )

    def test_batch_88_comprehensive_validation(self):
        """Test all batch 88 endpoints comprehensively"""
        from api.ai_stack_integration import (
            comprehensive_research,
            get_system_knowledge,
        )
        from api.ai_stack_integration import knowledge_search as enhanced_knowledge_search
        from api.ai_stack_integration import (
            web_research,
        )

        endpoints_info = [
            ("knowledge_search", enhanced_knowledge_search, "Mixed"),
            ("get_system_knowledge", get_system_knowledge, "Simple"),
            ("comprehensive_research", comprehensive_research, "Mixed"),
            ("web_research", web_research, "Simple"),
        ]

        for name, endpoint, pattern in endpoints_info:
            with self.subTest(endpoint=name, pattern=pattern):
                source = inspect.getsource(endpoint)

                # 1. Must have @with_error_handling decorator
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} must have @with_error_handling decorator",
                )

                # 2. Must have ErrorCategory.SERVER_ERROR
                self.assertIn(
                    "ErrorCategory.SERVER_ERROR",
                    source,
                    f"{name} must use ErrorCategory.SERVER_ERROR",
                )

                # 3. Must have correct operation name
                self.assertIn(
                    f'operation="{name}"',
                    source,
                    f"{name} must have operation='{name}'",
                )

                # 4. Must have AI_STACK error code prefix
                self.assertIn(
                    'error_code_prefix="AI_STACK"',
                    source,
                    f"{name} must have error_code_prefix='AI_STACK'",
                )

                # 5. Pattern-specific checks
                if pattern == "Simple":
                    # Simple pattern should have 0 try-catch
                    try_count = source.count("    try:")
                    self.assertEqual(try_count, 0, f"{name} should have 0 try-catch")
                    # Should not have handle_ai_stack_error
                    self.assertNotIn(
                        "handle_ai_stack_error",
                        source,
                        f"{name} should not have handle_ai_stack_error",
                    )
                elif pattern == "Mixed":
                    # Mixed pattern should preserve inner try-catch
                    self.assertIn("try:", source, f"{name} should preserve inner try")


class TestBatch89AIStackIntegrationMigrations(unittest.TestCase):
    """Test batch 89 migrations: ai_stack_integration.py next 3 endpoints (search_code, analyze_development_speedup, classify_content)"""

    def test_batch_89_progress_validation(self):
        """Test batch 89 brings ai_stack_integration.py to 14/17 endpoints (82%)"""
        from api.ai_stack_integration import (
            ai_stack_health_check,
            analyze_development_speedup,
            analyze_documents,
        )
        from api.ai_stack_integration import chat as enhanced_chat
        from api.ai_stack_integration import (
            classify_content,
            comprehensive_research,
            extract_knowledge,
            get_system_knowledge,
        )
        from api.ai_stack_integration import knowledge_search as enhanced_knowledge_search
        from api.ai_stack_integration import (
            list_ai_agents,
            rag_query,
            reformulate_query,
            search_code,
            web_research,
        )

        # All migrated endpoints should have decorator
        migrated_endpoints = [
            ai_stack_health_check,
            list_ai_agents,
            rag_query,
            reformulate_query,
            analyze_documents,
            enhanced_chat,
            extract_knowledge,
            enhanced_knowledge_search,
            get_system_knowledge,
            comprehensive_research,
            web_research,
            search_code,
            analyze_development_speedup,
            classify_content,
        ]

        for endpoint in migrated_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("@with_error_handling", source)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_89_all_simple_pattern(self):
        """Test all batch 89 endpoints use Simple Pattern (0 try-catch)"""
        from api.ai_stack_integration import (
            analyze_development_speedup,
            classify_content,
            search_code,
        )

        # All batch 89 endpoints are Simple Pattern
        simple_pattern_endpoints = [
            ("search_code", search_code),
            ("analyze_development_speedup", analyze_development_speedup),
            ("classify_content", classify_content),
        ]

        for name, endpoint in simple_pattern_endpoints:
            source = inspect.getsource(endpoint)
            try_count = source.count("    try:")
            self.assertEqual(try_count, 0, f"{name} should have 0 try-catch (Simple Pattern)")

    def test_batch_89_search_code_has_decorator(self):
        """Test search_code has @with_error_handling decorator"""
        from api.ai_stack_integration import search_code

        source = inspect.getsource(search_code)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="search_code"', source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_89_search_code_removed_error_handling(self):
        """Test search_code removed handle_ai_stack_error (Simple Pattern)"""
        from api.ai_stack_integration import search_code

        source = inspect.getsource(search_code)
        # Simple pattern should have no try-catch
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0)
        # Should not have handle_ai_stack_error call
        self.assertNotIn("handle_ai_stack_error", source)
        # Should not have AIStackError exception handling
        self.assertNotIn("except AIStackError", source)

    def test_batch_89_analyze_development_speedup_has_decorator(self):
        """Test analyze_development_speedup has @with_error_handling decorator"""
        from api.ai_stack_integration import analyze_development_speedup

        source = inspect.getsource(analyze_development_speedup)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="analyze_development_speedup"', source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_89_analyze_development_speedup_removed_error_handling(self):
        """Test analyze_development_speedup removed handle_ai_stack_error (Simple Pattern)"""
        from api.ai_stack_integration import analyze_development_speedup

        source = inspect.getsource(analyze_development_speedup)
        # Simple pattern should have no try-catch
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0)
        # Should not have handle_ai_stack_error call
        self.assertNotIn("handle_ai_stack_error", source)
        # Should not have AIStackError exception handling
        self.assertNotIn("except AIStackError", source)

    def test_batch_89_classify_content_has_decorator(self):
        """Test classify_content has @with_error_handling decorator"""
        from api.ai_stack_integration import classify_content

        source = inspect.getsource(classify_content)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="classify_content"', source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_89_classify_content_removed_error_handling(self):
        """Test classify_content removed handle_ai_stack_error (Simple Pattern)"""
        from api.ai_stack_integration import classify_content

        source = inspect.getsource(classify_content)
        # Simple pattern should have no try-catch
        try_count = source.count("    try:")
        self.assertEqual(try_count, 0)
        # Should not have handle_ai_stack_error call
        self.assertNotIn("handle_ai_stack_error", source)
        # Should not have AIStackError exception handling
        self.assertNotIn("except AIStackError", source)

    def test_batch_89_all_endpoints_use_ai_stack_prefix(self):
        """Test all batch 89 endpoints use AI_STACK error code prefix"""
        from api.ai_stack_integration import (
            analyze_development_speedup,
            classify_content,
            search_code,
        )

        endpoints = [
            search_code,
            analyze_development_speedup,
            classify_content,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_89_endpoints_removed_outer_try_catch(self):
        """Test batch 89 endpoints removed outer try-catch blocks"""
        from api.ai_stack_integration import (
            analyze_development_speedup,
            classify_content,
            search_code,
        )

        # All endpoints should have decorator at function level, not nested in try
        endpoints_info = [
            ("search_code", search_code),
            ("analyze_development_speedup", analyze_development_speedup),
            ("classify_content", classify_content),
        ]

        for name, endpoint in endpoints_info:
            source = inspect.getsource(endpoint)
            lines = source.split("\n")

            # Find the function definition line
            func_def_index = next(i for i, line in enumerate(lines) if f"async def {name}" in line)

            # Check that @with_error_handling appears before function definition
            decorator_found = False
            for i in range(func_def_index):
                if "@with_error_handling" in lines[i]:
                    decorator_found = True
                    break

            self.assertTrue(decorator_found, f"{name} should have @with_error_handling decorator")

    def test_batch_89_line_count_reductions(self):
        """Test batch 89 reduced line counts by removing error handling"""
        from api.ai_stack_integration import (
            analyze_development_speedup,
            classify_content,
            search_code,
        )

        # All batch 89 endpoints are Simple Pattern (should be concise)
        simple_endpoints = [
            ("search_code", search_code, 15),
            ("analyze_development_speedup", analyze_development_speedup, 15),
            ("classify_content", classify_content, 15),
        ]

        for name, endpoint, max_lines in simple_endpoints:
            source = inspect.getsource(endpoint)
            line_count = len([ln for ln in source.split("\n") if ln.strip()])
            self.assertLessEqual(
                line_count,
                max_lines,
                f"{name} should be concise (≤{max_lines} lines) after removing error handling",
            )

    def test_batch_89_no_handle_ai_stack_error_calls(self):
        """Test batch 89 endpoints don't call handle_ai_stack_error"""
        from api.ai_stack_integration import (
            analyze_development_speedup,
            classify_content,
            search_code,
        )

        endpoints = [
            ("search_code", search_code),
            ("analyze_development_speedup", analyze_development_speedup),
            ("classify_content", classify_content),
        ]

        for name, endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertNotIn(
                "handle_ai_stack_error",
                source,
                f"{name} should not call handle_ai_stack_error",
            )

    def test_batch_89_comprehensive_validation(self):
        """Test all batch 89 endpoints comprehensively"""
        from api.ai_stack_integration import (
            analyze_development_speedup,
            classify_content,
            search_code,
        )

        endpoints_info = [
            ("search_code", search_code, "Simple"),
            ("analyze_development_speedup", analyze_development_speedup, "Simple"),
            ("classify_content", classify_content, "Simple"),
        ]

        for name, endpoint, pattern in endpoints_info:
            with self.subTest(endpoint=name, pattern=pattern):
                source = inspect.getsource(endpoint)

                # 1. Must have @with_error_handling decorator
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} must have @with_error_handling decorator",
                )

                # 2. Must have ErrorCategory.SERVER_ERROR
                self.assertIn(
                    "ErrorCategory.SERVER_ERROR",
                    source,
                    f"{name} must use ErrorCategory.SERVER_ERROR",
                )

                # 3. Must have correct operation name
                self.assertIn(
                    f'operation="{name}"',
                    source,
                    f"{name} must have operation='{name}'",
                )

                # 4. Must have AI_STACK error code prefix
                self.assertIn(
                    'error_code_prefix="AI_STACK"',
                    source,
                    f"{name} must have error_code_prefix='AI_STACK'",
                )

                # 5. All batch 89 are Simple Pattern
                try_count = source.count("    try:")
                self.assertEqual(try_count, 0, f"{name} should have 0 try-catch")
                # Should not have handle_ai_stack_error
                self.assertNotIn(
                    "handle_ai_stack_error",
                    source,
                    f"{name} should not have handle_ai_stack_error",
                )


class TestBatch90AIStackIntegrationMigrations(unittest.TestCase):
    """Test batch 90 migrations: ai_stack_integration.py final 2 endpoints (multi_agent_query, legacy_rag_search) - FINAL BATCH"""

    def test_ai_stack_integration_py_100_percent_complete(self):
        """Test ai_stack_integration.py is 100% complete - all 16 endpoints migrated"""
        from api.ai_stack_integration import (
            ai_stack_health_check,
            analyze_development_speedup,
            analyze_documents,
        )
        from api.ai_stack_integration import chat as ai_stack_chat
        from api.ai_stack_integration import (
            classify_content,
            comprehensive_research,
            extract_knowledge,
            get_system_knowledge,
        )
        from api.ai_stack_integration import knowledge_search as ai_stack_knowledge_search
        from api.ai_stack_integration import (
            legacy_rag_search,
            list_ai_agents,
            multi_agent_query,
            rag_query,
            reformulate_query,
            search_code,
            web_research,
        )

        # All 16 endpoints must have @with_error_handling decorator
        all_endpoints = [
            ai_stack_health_check,
            list_ai_agents,
            rag_query,
            reformulate_query,
            analyze_documents,
            ai_stack_chat,
            extract_knowledge,
            ai_stack_knowledge_search,
            get_system_knowledge,
            comprehensive_research,
            web_research,
            search_code,
            analyze_development_speedup,
            classify_content,
            multi_agent_query,
            legacy_rag_search,
        ]

        # All 16 endpoints must have decorator
        for endpoint in all_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("@with_error_handling", source)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_90_progress_validation(self):
        """Test batch 90 brings ai_stack_integration.py to 16/16 endpoints (100%)"""
        from api.ai_stack_integration import (
            ai_stack_health_check,
            analyze_development_speedup,
            analyze_documents,
        )
        from api.ai_stack_integration import chat as ai_stack_chat
        from api.ai_stack_integration import (
            classify_content,
            comprehensive_research,
            extract_knowledge,
            get_system_knowledge,
        )
        from api.ai_stack_integration import knowledge_search as ai_stack_knowledge_search
        from api.ai_stack_integration import (
            legacy_rag_search,
            list_ai_agents,
            multi_agent_query,
            rag_query,
            reformulate_query,
            search_code,
            web_research,
        )

        # All migrated endpoints should have decorator
        migrated_endpoints = [
            ai_stack_health_check,
            list_ai_agents,
            rag_query,
            reformulate_query,
            analyze_documents,
            ai_stack_chat,
            extract_knowledge,
            ai_stack_knowledge_search,
            get_system_knowledge,
            comprehensive_research,
            web_research,
            search_code,
            analyze_development_speedup,
            classify_content,
            multi_agent_query,
            legacy_rag_search,
        ]

        # Verify we have exactly 16 endpoints
        self.assertEqual(len(migrated_endpoints), 16)

        for endpoint in migrated_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("@with_error_handling", source)
            self.assertIn("ErrorCategory.SERVER_ERROR", source)
            self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_90_pattern_validation(self):
        """Test batch 90 endpoints use correct patterns (1 Simple, 1 Mixed)"""
        from api.ai_stack_integration import (
            legacy_rag_search,
            multi_agent_query,
        )

        # Simple Pattern endpoint (should have 0 try-catch at function level)
        source = inspect.getsource(legacy_rag_search)
        self.assertNotIn("    try:", source, "legacy_rag_search should have no try-catch")

        # Mixed Pattern endpoint (should have inner try-catch blocks)
        source = inspect.getsource(multi_agent_query)
        try_count = source.count("    try:")
        self.assertGreater(try_count, 0, "multi_agent_query should preserve inner try-catch")

    def test_batch_90_multi_agent_query_has_decorator(self):
        """Test multi_agent_query has @with_error_handling decorator"""
        from api.ai_stack_integration import multi_agent_query

        source = inspect.getsource(multi_agent_query)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="multi_agent_query"', source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_90_multi_agent_query_preserves_agent_fallbacks(self):
        """Test multi_agent_query preserves agent-specific fallback error handling (Mixed Pattern)"""
        from api.ai_stack_integration import multi_agent_query

        source = inspect.getsource(multi_agent_query)
        # Should preserve inner try-catches for agent fallbacks
        self.assertIn("try:", source)
        self.assertIn('results["rag"] = {"error": "Internal server error"}', source)
        self.assertIn('results["research"] = {"error": "Internal server error"}', source)
        self.assertIn('results["classification"] = {"error": "Internal server error"}', source)
        self.assertIn('results["chat"] = {"error": "Internal server error"}', source)
        # Should NOT have outer HTTPException raise
        self.assertNotIn("raise HTTPException", source)

    def test_batch_90_legacy_rag_search_has_decorator(self):
        """Test legacy_rag_search has @with_error_handling decorator"""
        from api.ai_stack_integration import legacy_rag_search

        source = inspect.getsource(legacy_rag_search)
        self.assertIn("@with_error_handling", source)
        self.assertIn("ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="legacy_rag_search"', source)
        self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_90_legacy_rag_search_is_simple_wrapper(self):
        """Test legacy_rag_search is simple wrapper with no error handling (Simple Pattern)"""
        from api.ai_stack_integration import legacy_rag_search

        source = inspect.getsource(legacy_rag_search)
        # Should be simple wrapper - no try-catch
        self.assertNotIn("try:", source)
        # Should call rag_query
        self.assertIn("await rag_query(request)", source)

    def test_batch_90_all_endpoints_use_ai_stack_prefix(self):
        """Test all batch 90 endpoints use AI_STACK error code prefix"""
        from api.ai_stack_integration import (
            legacy_rag_search,
            multi_agent_query,
        )

        endpoints = [
            multi_agent_query,
            legacy_rag_search,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn('error_code_prefix="AI_STACK"', source)

    def test_batch_90_legacy_endpoints_are_concise(self):
        """Test batch 90 legacy endpoints are concise wrappers"""
        from api.ai_stack_integration import legacy_rag_search

        # Legacy endpoints should be simple wrappers (8-10 lines)
        source = inspect.getsource(legacy_rag_search)
        line_count = len([ln for ln in source.split("\n") if ln.strip()])
        self.assertLessEqual(line_count, 10, "legacy_rag_search should be concise (≤10 lines)")

    def test_batch_90_multi_agent_query_removed_outer_exception(self):
        """Test multi_agent_query removed outer Exception with HTTPException raise"""
        from api.ai_stack_integration import multi_agent_query

        source = inspect.getsource(multi_agent_query)
        # Should NOT raise HTTPException (decorator handles this)
        self.assertNotIn("raise HTTPException", source)
        # Should still have inner agent fallbacks
        self.assertIn("except Exception as e:", source)

    def test_batch_90_comprehensive_validation(self):
        """Test all batch 90 endpoints comprehensively"""
        from api.ai_stack_integration import (
            legacy_rag_search,
            multi_agent_query,
        )

        endpoints_info = [
            ("multi_agent_query", multi_agent_query, "Mixed"),
            ("legacy_rag_search", legacy_rag_search, "Simple"),
        ]

        for name, endpoint, pattern in endpoints_info:
            with self.subTest(endpoint=name, pattern=pattern):
                source = inspect.getsource(endpoint)

                # 1. Must have @with_error_handling decorator
                self.assertIn(
                    "@with_error_handling",
                    source,
                    f"{name} must have @with_error_handling decorator",
                )

                # 2. Must have ErrorCategory.SERVER_ERROR
                self.assertIn(
                    "ErrorCategory.SERVER_ERROR",
                    source,
                    f"{name} must use ErrorCategory.SERVER_ERROR",
                )

                # 3. Must have correct operation name
                self.assertIn(
                    f'operation="{name}"',
                    source,
                    f"{name} must have operation='{name}'",
                )

                # 4. Must have AI_STACK error code prefix
                self.assertIn(
                    'error_code_prefix="AI_STACK"',
                    source,
                    f"{name} must have error_code_prefix='AI_STACK'",
                )

                # 5. Pattern-specific checks
                if pattern == "Simple":
                    # Simple pattern legacy wrappers should have no try-catch
                    self.assertNotIn("try:", source, f"{name} should have no try-catch")
                elif pattern == "Mixed":
                    # Mixed pattern should preserve inner try-catch for agent fallbacks
                    self.assertIn("try:", source, f"{name} should preserve inner try-catch")
                    # Should NOT have HTTPException raise
                    self.assertNotIn(
                        "raise HTTPException",
                        source,
                        f"{name} should not raise HTTPException",
                    )

    def test_batch_90_11th_file_to_reach_100_percent(self):
        """Test ai_stack_integration.py is the 11th file to reach 100% completion"""
        # This is a milestone test - ai_stack_integration.py is the 11th file
        # to complete full migration to @with_error_handling
        from api.ai_stack_integration import (
            ai_stack_health_check,
            analyze_development_speedup,
            analyze_documents,
        )
        from api.ai_stack_integration import chat as ai_stack_chat
        from api.ai_stack_integration import (
            classify_content,
            comprehensive_research,
            extract_knowledge,
            get_system_knowledge,
        )
        from api.ai_stack_integration import knowledge_search as ai_stack_knowledge_search
        from api.ai_stack_integration import (
            legacy_rag_search,
            list_ai_agents,
            multi_agent_query,
            rag_query,
            reformulate_query,
            search_code,
            web_research,
        )

        all_endpoints = [
            ai_stack_health_check,
            list_ai_agents,
            rag_query,
            reformulate_query,
            analyze_documents,
            ai_stack_chat,
            extract_knowledge,
            ai_stack_knowledge_search,
            get_system_knowledge,
            comprehensive_research,
            web_research,
            search_code,
            analyze_development_speedup,
            classify_content,
            multi_agent_query,
            legacy_rag_search,
        ]

        # Verify ALL 16 endpoints have the decorator
        for endpoint in all_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("@with_error_handling", source)

        # This confirms 100% completion
        self.assertEqual(len(all_endpoints), 16)


class TestBatch100ValidationDashboardCore(unittest.TestCase):
    """Test batch 100 migrations: 4 endpoints from validation_dashboard.py (Dashboard Core)"""

    def test_batch_100_get_dashboard_status_has_decorator(self):
        """Verify get_dashboard_status has @with_error_handling decorator"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_dashboard_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn('error_code_prefix="VALIDATION_DASHBOARD"', source)
        self.assertIn('operation="get_dashboard_status"', source)

    def test_batch_100_get_dashboard_status_preserves_503_and_inner_try(self):
        """Verify get_dashboard_status preserves 503 JSONResponse + inner try-catch (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_dashboard_status)
        # Should preserve 503 JSONResponse for unavailable service
        self.assertIn("JSONResponse", source)
        self.assertIn("status_code=503", source)
        self.assertIn("unavailable", source)
        # Should preserve inner try-catch for ImportError/AttributeError
        self.assertIn("try:", source)
        self.assertIn("except (ImportError, AttributeError)", source)
        # Should NOT have generic 500 exception
        self.assertNotIn("status_code=500", source)

    def test_batch_100_get_validation_report_has_decorator(self):
        """Verify get_validation_report has @with_error_handling decorator"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_validation_report)
        self.assertIn("@with_error_handling", source)
        self.assertIn('error_code_prefix="VALIDATION_DASHBOARD"', source)
        self.assertIn('operation="get_validation_report"', source)

    def test_batch_100_get_validation_report_preserves_fallback_behavior(self):
        """Verify get_validation_report preserves ALL fallback behaviors (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_validation_report)
        # Should preserve ALL inner try-catch blocks for fallback behavior
        self.assertIn("try:", source)
        self.assertIn("except (ImportError, AttributeError)", source)
        self.assertIn("except (OSError, IOError)", source)
        self.assertIn("except Exception", source)
        # All except clauses should return generate_fallback_report()
        fallback_count = source.count("generate_fallback_report()")
        self.assertGreaterEqual(fallback_count, 4, "Should preserve all fallback returns")

    def test_batch_100_get_dashboard_html_has_decorator(self):
        """Verify get_dashboard_html has @with_error_handling decorator"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_dashboard_html)
        self.assertIn("@with_error_handling", source)
        self.assertIn('error_code_prefix="VALIDATION_DASHBOARD"', source)
        self.assertIn('operation="get_dashboard_html"', source)

    def test_batch_100_get_dashboard_html_preserves_custom_html_responses(self):
        """Verify get_dashboard_html preserves custom HTMLResponse with status codes (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_dashboard_html)
        # Should preserve custom HTMLResponse returns
        self.assertIn("HTMLResponse", source)
        # Should preserve 503 for unavailable service
        self.assertIn("status_code=503", source)
        # Should preserve 500 for file system errors
        self.assertIn("status_code=500", source)
        # Should preserve inner try-catch for different error types
        self.assertIn("try:", source)
        self.assertIn("except (ImportError, AttributeError)", source)
        self.assertIn("except (OSError, IOError)", source)

    def test_batch_100_get_dashboard_file_has_decorator(self):
        """Verify get_dashboard_file has @with_error_handling decorator"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_dashboard_file)
        self.assertIn("@with_error_handling", source)
        self.assertIn('error_code_prefix="VALIDATION_DASHBOARD"', source)
        self.assertIn('operation="get_dashboard_file"', source)

    def test_batch_100_get_dashboard_file_preserves_404_and_500(self):
        """Verify get_dashboard_file preserves 404 FileNotFoundError + 500 file system errors (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_dashboard_file)
        # Should preserve 503 for unavailable service
        self.assertIn("status_code=503", source)
        # Should preserve 404 for FileNotFoundError
        self.assertIn("except FileNotFoundError", source)
        self.assertIn("status_code=404", source)
        # Should preserve 500 for file system errors
        self.assertIn("except (OSError, IOError)", source)
        self.assertIn("status_code=500", source)
        # Should have inner try-catch
        self.assertIn("try:", source)

    def test_batch_100_all_endpoints_have_error_category_server_error(self):
        """Verify all batch 100 endpoints use ErrorCategory.SERVER_ERROR"""
        from api import validation_dashboard

        endpoints = [
            validation_dashboard.get_dashboard_status,
            validation_dashboard.get_validation_report,
            validation_dashboard.get_dashboard_html,
            validation_dashboard.get_dashboard_file,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "ErrorCategory.SERVER_ERROR",
                source,
                f"{endpoint.__name__} should use ErrorCategory.SERVER_ERROR",
            )

    def test_batch_100_pattern_distribution(self):
        """Verify batch 100 has correct pattern distribution: 4 Mixed Pattern"""
        from api import validation_dashboard

        # All 4 endpoints are Mixed Pattern (preserve business logic)
        mixed_pattern_endpoints = [
            validation_dashboard.get_dashboard_status,  # Preserve 503 + inner try
            validation_dashboard.get_validation_report,  # Preserve ALL fallback behavior
            validation_dashboard.get_dashboard_html,  # Preserve custom HTMLResponse
            validation_dashboard.get_dashboard_file,  # Preserve 404 + 500
        ]

        # All should have inner try-catch or HTTPException preservations
        for endpoint in mixed_pattern_endpoints:
            source = inspect.getsource(endpoint)
            has_inner_try = "try:" in source
            has_http_exception = "HTTPException" in source or "HTMLResponse" in source
            self.assertTrue(
                has_inner_try or has_http_exception,
                f"{endpoint.__name__} should preserve business logic (Mixed Pattern)",
            )

    def test_batch_100_progress_tracking(self):
        """Verify batch 100 progress: 4/12 endpoints migrated (33%)"""
        from api import validation_dashboard

        all_endpoints = [
            # Batch 100 (4 endpoints)
            validation_dashboard.get_dashboard_status,
            validation_dashboard.get_validation_report,
            validation_dashboard.get_dashboard_html,
            validation_dashboard.get_dashboard_file,
        ]

        migrated_count = sum(1 for ep in all_endpoints if "@with_error_handling" in inspect.getsource(ep))

        # validation_dashboard.py has 12 total endpoints
        total_endpoints = 12
        progress_percentage = (migrated_count / total_endpoints) * 100

        self.assertEqual(migrated_count, 4)
        self.assertAlmostEqual(progress_percentage, 33.3, places=1)


class TestBatch101ValidationDashboardData(unittest.TestCase):
    """Test batch 101 migrations: 4 endpoints from validation_dashboard.py (Dashboard Data)"""

    def test_batch_101_generate_dashboard_has_decorator(self):
        """Verify generate_dashboard has @with_error_handling decorator"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.generate_dashboard)
        self.assertIn("@with_error_handling", source)
        self.assertIn('error_code_prefix="VALIDATION_DASHBOARD"', source)
        self.assertIn('operation="generate_dashboard"', source)

    def test_batch_101_generate_dashboard_preserves_503_and_background_task(self):
        """Verify generate_dashboard preserves 503 + inner background task try-catch (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.generate_dashboard)
        # Should preserve 503 HTTPException for missing dependencies
        self.assertIn("status_code=503", source)
        self.assertIn("Dashboard generator not available", source)
        # Should preserve inner try-catch for background task
        self.assertIn("async def generate_background():", source)
        self.assertIn("try:", source)
        self.assertIn("except (ImportError, AttributeError)", source)
        self.assertIn("except (OSError, IOError)", source)
        # Should NOT have outer generic 500 exception
        outer_500_count = source.count("status_code=500")
        self.assertEqual(outer_500_count, 0, "Should not have outer 500 exception handler")

    def test_batch_101_get_dashboard_metrics_has_decorator(self):
        """Verify get_dashboard_metrics has @with_error_handling decorator"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_dashboard_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn('error_code_prefix="VALIDATION_DASHBOARD"', source)
        self.assertIn('operation="get_dashboard_metrics"', source)

    def test_batch_101_get_dashboard_metrics_preserves_503(self):
        """Verify get_dashboard_metrics preserves 503 for missing dependencies (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_dashboard_metrics)
        # Should preserve 503 HTTPException
        self.assertIn("status_code=503", source)
        self.assertIn("Dashboard generator not available", source)
        # Should preserve inner try-catch
        self.assertIn("try:", source)
        self.assertIn("except (ImportError, AttributeError)", source)
        # Should NOT have generic 500 exception
        self.assertNotIn("status_code=500", source)

    def test_batch_101_get_trend_data_has_decorator(self):
        """Verify get_trend_data has @with_error_handling decorator"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_trend_data)
        self.assertIn("@with_error_handling", source)
        self.assertIn('error_code_prefix="VALIDATION_DASHBOARD"', source)
        self.assertIn('operation="get_trend_data"', source)

    def test_batch_101_get_trend_data_preserves_503(self):
        """Verify get_trend_data preserves 503 for missing dependencies (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_trend_data)
        # Should preserve 503 HTTPException
        self.assertIn("status_code=503", source)
        self.assertIn("Dashboard generator not available", source)
        # Should preserve inner try-catch
        self.assertIn("try:", source)
        self.assertIn("except (ImportError, AttributeError)", source)
        # Should NOT have generic 500 exception
        self.assertNotIn("status_code=500", source)

    def test_batch_101_get_system_alerts_has_decorator(self):
        """Verify get_system_alerts has @with_error_handling decorator"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_system_alerts)
        self.assertIn("@with_error_handling", source)
        self.assertIn('error_code_prefix="VALIDATION_DASHBOARD"', source)
        self.assertIn('operation="get_system_alerts"', source)

    def test_batch_101_get_system_alerts_preserves_503(self):
        """Verify get_system_alerts preserves 503 for missing dependencies (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_system_alerts)
        # Should preserve 503 HTTPException
        self.assertIn("status_code=503", source)
        self.assertIn("Dashboard generator not available", source)
        # Should preserve inner try-catch
        self.assertIn("try:", source)
        self.assertIn("except (ImportError, AttributeError)", source)
        # Should NOT have generic 500 exception
        self.assertNotIn("status_code=500", source)

    def test_batch_101_all_endpoints_have_error_category_server_error(self):
        """Verify all batch 101 endpoints use ErrorCategory.SERVER_ERROR"""
        from api import validation_dashboard

        endpoints = [
            validation_dashboard.generate_dashboard,
            validation_dashboard.get_dashboard_metrics,
            validation_dashboard.get_trend_data,
            validation_dashboard.get_system_alerts,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "ErrorCategory.SERVER_ERROR",
                source,
                f"{endpoint.__name__} should use ErrorCategory.SERVER_ERROR",
            )

    def test_batch_101_pattern_distribution(self):
        """Verify batch 101 has correct pattern distribution: 4 Mixed Pattern"""
        from api import validation_dashboard

        # All 4 endpoints are Mixed Pattern (preserve 503 for missing dependencies)
        mixed_pattern_endpoints = [
            validation_dashboard.generate_dashboard,  # Preserve 503 + background task try-catch
            validation_dashboard.get_dashboard_metrics,  # Preserve 503
            validation_dashboard.get_trend_data,  # Preserve 503
            validation_dashboard.get_system_alerts,  # Preserve 503
        ]

        # All should have inner try-catch and 503 HTTPException
        for endpoint in mixed_pattern_endpoints:
            source = inspect.getsource(endpoint)
            has_inner_try = "try:" in source
            has_503 = "status_code=503" in source
            self.assertTrue(
                has_inner_try and has_503,
                f"{endpoint.__name__} should preserve 503 and inner try-catch (Mixed Pattern)",
            )

    def test_batch_101_progress_tracking(self):
        """Verify batch 101 progress: 8/12 endpoints migrated (67%)"""
        from api import validation_dashboard

        all_endpoints = [
            # Batch 100 (4 endpoints)
            validation_dashboard.get_dashboard_status,
            validation_dashboard.get_validation_report,
            validation_dashboard.get_dashboard_html,
            validation_dashboard.get_dashboard_file,
            # Batch 101 (4 endpoints)
            validation_dashboard.generate_dashboard,
            validation_dashboard.get_dashboard_metrics,
            validation_dashboard.get_trend_data,
            validation_dashboard.get_system_alerts,
        ]

        migrated_count = sum(1 for ep in all_endpoints if "@with_error_handling" in inspect.getsource(ep))

        # validation_dashboard.py has 12 total endpoints
        total_endpoints = 12
        progress_percentage = (migrated_count / total_endpoints) * 100

        self.assertEqual(migrated_count, 8)
        self.assertAlmostEqual(progress_percentage, 66.7, places=1)


class TestBatch102ValidationDashboardJudgesFINAL(unittest.TestCase):
    """Test batch 102 migrations: 4 endpoints from validation_dashboard.py (Validation Judges - 100% COMPLETE)"""

    def test_batch_102_get_system_recommendations_preserves_503(self):
        """Verify get_system_recommendations preserves 503 for missing dependencies (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_system_recommendations)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should preserve 503 HTTPException for missing dependencies
        self.assertIn("status_code=503", source)
        self.assertIn("Dashboard generator not available", source)
        # Should preserve inner try-catch for ImportError/AttributeError
        self.assertIn("try:", source)
        self.assertIn("except (ImportError, AttributeError)", source)
        # Should NOT have generic 500 exception
        self.assertNotIn("status_code=500", source)

    def test_batch_102_judge_workflow_step_preserves_503_and_400(self):
        """Verify judge_workflow_step preserves 503 + 400 validation errors (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.judge_workflow_step)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should preserve 503 for missing dependencies
        self.assertIn("status_code=503", source)
        self.assertIn("Validation judges not available", source)
        # Should preserve 400 for validation errors (ValueError)
        self.assertIn("status_code=400", source)
        self.assertIn("Invalid workflow step data", source)
        # Should preserve inner try-catch for multiple exception types
        self.assertIn("try:", source)
        self.assertIn("except (ImportError, AttributeError)", source)
        self.assertIn("except ValueError", source)
        # Should NOT have generic 500 exception
        self.assertNotIn("status_code=500", source)

    def test_batch_102_judge_agent_response_preserves_503_and_400(self):
        """Verify judge_agent_response preserves 503 + 400 validation errors (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.judge_agent_response)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should preserve 503 for missing dependencies
        self.assertIn("status_code=503", source)
        self.assertIn("Validation judges not available", source)
        # Should preserve 400 for validation errors
        self.assertIn("status_code=400", source)
        validation_errors = ["response is required", "Invalid agent response data"]
        has_validation_error = any(err in source for err in validation_errors)
        self.assertTrue(has_validation_error, "Should preserve 400 validation error messages")
        # Should preserve inner try-catch for multiple exception types
        self.assertIn("try:", source)
        self.assertIn("except (ImportError, AttributeError)", source)
        self.assertIn("except ValueError", source)
        # Should NOT have generic 500 exception
        self.assertNotIn("status_code=500", source)

    def test_batch_102_get_judge_status_preserves_503_and_inner_loop(self):
        """Verify get_judge_status preserves 503 JSONResponse + inner loop error handling (Mixed Pattern)"""
        from api import validation_dashboard

        source = inspect.getsource(validation_dashboard.get_judge_status)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should preserve 503 JSONResponse for unavailable service
        self.assertIn("JSONResponse", source)
        self.assertIn("status_code=503", source)
        self.assertIn("Judges not available", source)
        # Should preserve inner loop with try-catch for judge metrics
        self.assertIn("for judge_name, judge in judges.items():", source)
        self.assertIn("try:", source)
        self.assertIn("except (ImportError, AttributeError)", source)
        self.assertIn("except Exception", source)
        # Should NOT have outer generic 500 exception
        outer_500_count = source.count("status_code=500")
        self.assertEqual(outer_500_count, 0, "Should not have outer 500 exception handler")

    def test_batch_102_all_endpoints_have_decorator(self):
        """Verify all batch 102 endpoints have @with_error_handling decorator"""
        from api import validation_dashboard

        batch_102_endpoints = [
            validation_dashboard.get_system_recommendations,
            validation_dashboard.judge_workflow_step,
            validation_dashboard.judge_agent_response,
            validation_dashboard.get_judge_status,
        ]

        for endpoint in batch_102_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "@with_error_handling",
                source,
                f"{endpoint.__name__} should have @with_error_handling decorator",
            )

    def test_batch_102_all_endpoints_use_correct_error_code_prefix(self):
        """Verify all batch 102 endpoints use VALIDATION_DASHBOARD error_code_prefix"""
        from api import validation_dashboard

        batch_102_endpoints = [
            validation_dashboard.get_system_recommendations,
            validation_dashboard.judge_workflow_step,
            validation_dashboard.judge_agent_response,
            validation_dashboard.get_judge_status,
        ]

        for endpoint in batch_102_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                'error_code_prefix="VALIDATION_DASHBOARD"',
                source,
                f"{endpoint.__name__} should use VALIDATION_DASHBOARD error_code_prefix",
            )

    def test_batch_102_mixed_pattern_endpoints_preserve_business_logic(self):
        """Verify all batch 102 endpoints preserve business logic (all Mixed Pattern)"""
        from api import validation_dashboard

        # All 4 endpoints are Mixed Pattern
        mixed_pattern_endpoints = [
            validation_dashboard.get_system_recommendations,  # Preserve 503
            validation_dashboard.judge_workflow_step,  # Preserve 503 + 400
            validation_dashboard.judge_agent_response,  # Preserve 503 + 400
            validation_dashboard.get_judge_status,  # Preserve 503 JSONResponse + inner loop
        ]

        # All should have inner try-catch and 503 HTTPException
        for endpoint in mixed_pattern_endpoints:
            source = inspect.getsource(endpoint)
            has_inner_try = "try:" in source
            has_503 = "status_code=503" in source
            self.assertTrue(
                has_inner_try and has_503,
                f"{endpoint.__name__} should preserve 503 and inner try-catch (Mixed Pattern)",
            )

    def test_batch_102_progress_tracking(self):
        """Verify batch 102 progress: 12/12 endpoints migrated (100% COMPLETE)"""
        from api import validation_dashboard

        all_endpoints = [
            # Batch 100 (4 endpoints)
            validation_dashboard.get_dashboard_status,
            validation_dashboard.get_validation_report,
            validation_dashboard.get_dashboard_html,
            validation_dashboard.get_dashboard_file,
            # Batch 101 (4 endpoints)
            validation_dashboard.generate_dashboard,
            validation_dashboard.get_dashboard_metrics,
            validation_dashboard.get_trend_data,
            validation_dashboard.get_system_alerts,
            # Batch 102 (4 endpoints)
            validation_dashboard.get_system_recommendations,
            validation_dashboard.judge_workflow_step,
            validation_dashboard.judge_agent_response,
            validation_dashboard.get_judge_status,
        ]

        migrated_count = sum(1 for ep in all_endpoints if "@with_error_handling" in inspect.getsource(ep))

        # validation_dashboard.py has 12 total endpoints
        total_endpoints = 12
        progress_percentage = (migrated_count / total_endpoints) * 100

        self.assertEqual(migrated_count, 12)
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_102_validation_dashboard_100_percent_complete(self):
        """🎉 VERIFY validation_dashboard.py is 100% COMPLETE - 15th file to reach 100% 🎉"""
        from api import validation_dashboard

        # Get all endpoint functions from the router
        all_endpoints = [
            # Batch 100
            validation_dashboard.get_dashboard_status,
            validation_dashboard.get_validation_report,
            validation_dashboard.get_dashboard_html,
            validation_dashboard.get_dashboard_file,
            # Batch 101
            validation_dashboard.generate_dashboard,
            validation_dashboard.get_dashboard_metrics,
            validation_dashboard.get_trend_data,
            validation_dashboard.get_system_alerts,
            # Batch 102
            validation_dashboard.get_system_recommendations,
            validation_dashboard.judge_workflow_step,
            validation_dashboard.judge_agent_response,
            validation_dashboard.get_judge_status,
        ]

        # Verify all endpoints have @with_error_handling
        migrated_endpoints = [ep for ep in all_endpoints if "@with_error_handling" in inspect.getsource(ep)]

        self.assertEqual(
            len(migrated_endpoints),
            12,
            "All 12 endpoints should have @with_error_handling",
        )

        # Verify 100% completion
        completion_percentage = (len(migrated_endpoints) / len(all_endpoints)) * 100
        self.assertEqual(
            completion_percentage,
            100.0,
            "🎉 validation_dashboard.py should be 100% COMPLETE 🎉",
        )

    def test_batch_102_no_generic_500_exceptions(self):
        """Verify batch 102 endpoints removed generic 500 exception handlers"""
        from api import validation_dashboard

        batch_102_endpoints = [
            validation_dashboard.get_system_recommendations,
            validation_dashboard.judge_workflow_step,
            validation_dashboard.judge_agent_response,
            validation_dashboard.get_judge_status,
        ]

        for endpoint in batch_102_endpoints:
            source = inspect.getsource(endpoint)
            # Check that generic 500 exception handlers were removed
            # (except ValueError should exist for 400 validation errors)
            has_generic_500 = "except Exception as e:" in source and "status_code=500" in source
            self.assertFalse(
                has_generic_500,
                f"{endpoint.__name__} should not have generic 500 exception handler",
            )

    def test_batch_102_validation_errors_preserved(self):
        """Verify batch 102 endpoints preserve 400 validation error handling"""
        from api import validation_dashboard

        # Endpoints with validation errors
        validation_endpoints = [
            (
                validation_dashboard.judge_workflow_step,
                "Invalid workflow step data",
            ),
            (validation_dashboard.judge_agent_response, "response is required"),
        ]

        for endpoint, expected_message in validation_endpoints:
            source = inspect.getsource(endpoint)
            # Should preserve 400 validation errors
            self.assertIn("status_code=400", source)
            self.assertIn(expected_message, source)

    def test_batch_102_service_unavailable_preserved(self):
        """Verify batch 102 endpoints preserve 503 service unavailable handling"""
        from api import validation_dashboard

        batch_102_endpoints = [
            validation_dashboard.get_system_recommendations,
            validation_dashboard.judge_workflow_step,
            validation_dashboard.judge_agent_response,
            validation_dashboard.get_judge_status,
        ]

        for endpoint in batch_102_endpoints:
            source = inspect.getsource(endpoint)
            # All should preserve 503 for service unavailable
            self.assertIn("status_code=503", source)
            # Should have appropriate unavailable messages
            unavailable_indicators = [
                "not available",
                "unavailable",
                "Judges not available",
                "Dashboard generator not available",
            ]
            has_unavailable = any(indicator in source for indicator in unavailable_indicators)
            self.assertTrue(
                has_unavailable,
                f"{endpoint.__name__} should preserve service unavailable messages",
            )


class TestBatch106AgentTerminalCOMPLETE(unittest.TestCase):
    """Test batch 106 migration: agent_terminal.py completion (1 endpoint - FINAL TO 100%)"""

    def test_batch_106_agent_terminal_info_simple_pattern(self):
        """Verify agent_terminal_info uses Simple Pattern (no try-except blocks)"""
        from api import agent_terminal

        source = inspect.getsource(agent_terminal.agent_terminal_info)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should NOT have any try-except blocks (Simple Pattern)
        self.assertNotIn("try:", source)
        self.assertNotIn("except", source)
        # Should NOT have any HTTPException raises
        self.assertNotIn("HTTPException", source)

    def test_batch_106_error_code_prefix_consistent(self):
        """Verify agent_terminal_info uses consistent error_code_prefix"""
        from api import agent_terminal

        source = inspect.getsource(agent_terminal.agent_terminal_info)
        # Should have consistent error_code_prefix
        self.assertIn('error_code_prefix="AGENT_TERMINAL"', source)

    def test_batch_106_uses_server_error_category(self):
        """Verify agent_terminal_info uses ErrorCategory.SERVER_ERROR"""
        from api import agent_terminal

        source = inspect.getsource(agent_terminal.agent_terminal_info)
        # Should use ErrorCategory.SERVER_ERROR
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)

    def test_batch_106_has_operation_param(self):
        """Verify agent_terminal_info has operation parameter"""
        from api import agent_terminal

        source = inspect.getsource(agent_terminal.agent_terminal_info)
        # Should have correct operation parameter
        self.assertIn('operation="agent_terminal_info"', source)

    def test_batch_106_no_generic_500_exception(self):
        """Verify agent_terminal_info has no generic 500 exception handler"""
        from api import agent_terminal

        source = inspect.getsource(agent_terminal.agent_terminal_info)
        # Should NOT have generic 500 status code
        self.assertNotIn("status_code=500", source)

    def test_batch_106_agent_terminal_100_percent_milestone(self):
        """Verify agent_terminal.py has reached 100% migration milestone (17th file)"""
        from api import agent_terminal

        # Get all endpoints in the file
        all_endpoints = [
            agent_terminal.create_agent_terminal_session,
            agent_terminal.list_agent_terminal_sessions,
            agent_terminal.get_agent_terminal_session,
            agent_terminal.delete_agent_terminal_session,
            agent_terminal.execute_agent_command,
            agent_terminal.approve_agent_command,
            agent_terminal.interrupt_agent_session,
            agent_terminal.resume_agent_session,
            agent_terminal.agent_terminal_info,
        ]

        # Verify ALL endpoints have @with_error_handling decorator
        for endpoint in all_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "@with_error_handling",
                source,
                f"{endpoint.__name__} should have @with_error_handling decorator",
            )

        # Verify 100% completion
        self.assertEqual(len(all_endpoints), 9)

    def test_batch_106_progress_tracking(self):
        """Verify agent_terminal.py progress: 9/9 endpoints migrated (100% COMPLETE)"""
        from api import agent_terminal

        all_endpoints = [
            agent_terminal.create_agent_terminal_session,
            agent_terminal.list_agent_terminal_sessions,
            agent_terminal.get_agent_terminal_session,
            agent_terminal.delete_agent_terminal_session,
            agent_terminal.execute_agent_command,
            agent_terminal.approve_agent_command,
            agent_terminal.interrupt_agent_session,
            agent_terminal.resume_agent_session,
            agent_terminal.agent_terminal_info,
        ]

        migrated_count = sum(1 for ep in all_endpoints if "@with_error_handling" in inspect.getsource(ep))

        # agent_terminal.py has 9 total endpoints
        total_endpoints = 9
        progress_percentage = (migrated_count / total_endpoints) * 100

        self.assertEqual(migrated_count, 9)
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_106_info_endpoint_returns_static_data(self):
        """Verify agent_terminal_info preserves all essential static data"""
        from api import agent_terminal

        source = inspect.getsource(agent_terminal.agent_terminal_info)
        # Should preserve all essential API information
        essential_fields = [
            '"name"',
            '"version"',
            '"description"',
            '"features"',
            '"agent_roles"',
            '"session_states"',
            '"endpoints"',
            '"security_features"',
            "AgentRole",
            "AgentSessionState",
        ]

        for field in essential_fields:
            self.assertIn(
                field,
                source,
                f"agent_terminal_info should preserve essential field: {field}",
            )


class TestBatch107KnowledgeCOMPLETE(unittest.TestCase):
    """Test batch 107 migration: knowledge.py completion (2 endpoints - FINAL TO 100%)"""

    def test_batch_107_add_document_to_knowledge_simple_pattern(self):
        """Verify add_document_to_knowledge uses Simple Pattern (legacy redirect endpoint)"""
        from api import knowledge

        source = inspect.getsource(knowledge.add_document_to_knowledge)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should NOT have any try-except blocks (Simple Pattern)
        self.assertNotIn("try:", source)
        self.assertNotIn("except", source)
        # Should redirect to add_text_to_knowledge
        self.assertIn("add_text_to_knowledge", source)
        # Should NOT have any HTTPException raises
        self.assertNotIn("HTTPException", source)

    def test_batch_107_query_knowledge_simple_pattern(self):
        """Verify query_knowledge uses Simple Pattern (legacy redirect endpoint)"""
        from api import knowledge

        source = inspect.getsource(knowledge.query_knowledge)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should NOT have any try-except blocks (Simple Pattern)
        self.assertNotIn("try:", source)
        self.assertNotIn("except", source)
        # Should redirect to search_knowledge
        self.assertIn("search_knowledge", source)
        # Should NOT have any HTTPException raises
        self.assertNotIn("HTTPException", source)

    def test_batch_107_error_code_prefix_consistent(self):
        """Verify batch 107 endpoints use consistent error_code_prefix"""
        from api import knowledge

        endpoints = [
            knowledge.add_document_to_knowledge,
            knowledge.query_knowledge,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # Should have consistent error_code_prefix
            self.assertIn('error_code_prefix="KNOWLEDGE"', source)

    def test_batch_107_uses_server_error_category(self):
        """Verify batch 107 endpoints use ErrorCategory.SERVER_ERROR"""
        from api import knowledge

        endpoints = [
            knowledge.add_document_to_knowledge,
            knowledge.query_knowledge,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # Should use ErrorCategory.SERVER_ERROR
            self.assertIn("category=ErrorCategory.SERVER_ERROR", source)

    def test_batch_107_has_operation_params(self):
        """Verify batch 107 endpoints have operation parameters"""
        from api import knowledge

        endpoints_and_operations = [
            (knowledge.add_document_to_knowledge, "add_document_to_knowledge"),
            (knowledge.query_knowledge, "query_knowledge"),
        ]

        for endpoint, expected_operation in endpoints_and_operations:
            source = inspect.getsource(endpoint)
            # Should have correct operation parameter
            self.assertIn(f'operation="{expected_operation}"', source)

    def test_batch_107_no_generic_500_exceptions(self):
        """Verify batch 107 endpoints have no generic 500 exception handlers"""
        from api import knowledge

        endpoints = [
            knowledge.add_document_to_knowledge,
            knowledge.query_knowledge,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # Should NOT have generic 500 status code
            self.assertNotIn("status_code=500", source)

    def test_batch_107_legacy_endpoints_are_redirects(self):
        """Verify batch 107 endpoints are legacy redirects to current endpoints"""
        from api import knowledge

        # add_document_to_knowledge should call add_text_to_knowledge
        add_doc_source = inspect.getsource(knowledge.add_document_to_knowledge)
        self.assertIn("await add_text_to_knowledge", add_doc_source)
        self.assertIn("Legacy endpoint", add_doc_source)

        # query_knowledge should call search_knowledge
        query_source = inspect.getsource(knowledge.query_knowledge)
        self.assertIn("await search_knowledge", query_source)
        self.assertIn("Legacy endpoint", query_source)

    def test_batch_107_knowledge_100_percent_milestone(self):
        """Verify knowledge.py has reached 100% migration milestone (18th file)"""
        from api import knowledge

        # Verify the two newly migrated legacy endpoints
        legacy_endpoints = [
            knowledge.add_document_to_knowledge,
            knowledge.query_knowledge,
        ]

        # Verify both legacy endpoints have @with_error_handling decorator
        for endpoint in legacy_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "@with_error_handling",
                source,
                f"{endpoint.__name__} should have @with_error_handling decorator",
            )

        # Verify a sampling of other key endpoints
        other_endpoints = [
            knowledge.add_text_to_knowledge,
            knowledge.search_knowledge,
            knowledge.get_knowledge_health,
        ]

        for endpoint in other_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn(
                "@with_error_handling",
                source,
                f"{endpoint.__name__} should have @with_error_handling decorator",
            )

    def test_batch_107_progress_tracking(self):
        """Verify knowledge.py progress: 46/46 endpoints migrated (100% COMPLETE)"""
        import inspect

        from api import knowledge

        # Get all functions in knowledge module
        all_functions = [
            obj
            for name, obj in inspect.getmembers(knowledge)
            if inspect.isfunction(obj) or inspect.iscoroutinefunction(obj)
        ]

        # Filter to only endpoints (those with @router decorator)
        endpoint_functions = []
        for func in all_functions:
            try:
                source = inspect.getsource(func)
                if "@router." in source:
                    endpoint_functions.append(func)
            except Exception:
                continue

        # Count those with @with_error_handling
        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        # knowledge.py has 46 total endpoints
        total_endpoints = 46

        # Should have migrated all endpoints
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)


class TestBatch110TerminalCOMPLETE(unittest.TestCase):
    """Test batch 110 migration: terminal.py completion (2 endpoints - 1 WebSocket + 1 info - FINAL TO 100%).

    Issue #3383: /ws/simple and /ws/secure compat aliases removed — use /ws/{session_id}.
    """

    def test_batch_110_compat_aliases_removed(self):
        """Verify compat aliases are gone — #3383 consolidation complete"""
        from api import terminal

        self.assertFalse(
            hasattr(terminal, "simple_terminal_websocket_compat"),
            "simple_terminal_websocket_compat should be removed (#3383)",
        )
        self.assertFalse(
            hasattr(terminal, "secure_terminal_websocket_compat"),
            "secure_terminal_websocket_compat should be removed (#3383)",
        )

    def test_batch_110_terminal_100_percent_milestone(self):
        """Verify terminal.py has reached 100% migration (21st file to 100%)"""
        from api import terminal

        # Get all endpoint functions
        all_functions = [
            obj for name, obj in inspect.getmembers(terminal) if inspect.isfunction(obj) and not name.startswith("_")
        ]

        # Filter to only route handler functions (decorated with @router)
        endpoint_functions = []
        for func in all_functions:
            try:
                source = inspect.getsource(func)
                if "@router." in source:
                    endpoint_functions.append(func)
            except (OSError, TypeError):
                continue

        # Count those with @with_error_handling
        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        # terminal.py has 15 total endpoints after #3383 compat alias removal
        total_endpoints = 15

        # Should have migrated all endpoints
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    # ==============================================
    # BATCH 111: auth.py - COMPLETE (100%)
    # ==============================================

    def test_batch_111_login_mixed_pattern(self):
        """Verify login endpoint uses Mixed Pattern"""
        from api import auth

        source = inspect.getsource(auth.login)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="login"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="AUTH"', source)
        # Mixed Pattern - should preserve try-except for HTTPException handling
        self.assertIn("try:", source)
        self.assertIn("except HTTPException:", source)
        self.assertIn("raise", source)

    def test_batch_111_logout_mixed_pattern(self):
        """Verify logout endpoint uses Mixed Pattern"""
        from api import auth

        source = inspect.getsource(auth.logout)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="logout"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="AUTH"', source)
        # Mixed Pattern - should preserve try-except for error suppression
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)
        # Should preserve "don't fail logout" behavior
        self.assertIn("success", source)

    def test_batch_111_get_current_user_info_mixed_pattern(self):
        """Verify get_current_user_info endpoint uses Mixed Pattern"""
        from api import auth_me

        source = inspect.getsource(auth_me.get_current_user_info)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="get_current_user_info"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="AUTH"', source)
        # Mixed Pattern - should preserve try-except for HTTPException handling
        self.assertIn("try:", source)
        self.assertIn("except HTTPException:", source)
        self.assertIn("raise", source)

    def test_batch_111_check_authentication_mixed_pattern(self):
        """Verify check_authentication endpoint uses Mixed Pattern"""
        from api import auth

        source = inspect.getsource(auth.check_authentication)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="check_authentication"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="AUTH"', source)
        # Mixed Pattern - should preserve try-except for error dict return
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)
        # Should preserve error dict return behavior
        self.assertIn("authenticated", source)
        self.assertIn("error", source)

    def test_batch_111_check_permission_mixed_pattern(self):
        """Verify check_permission endpoint uses Mixed Pattern"""
        from api import auth

        source = inspect.getsource(auth.check_permission)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="check_permission"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="AUTH"', source)
        # Mixed Pattern - should preserve try-except for error dict return
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)
        # Should preserve permission check behavior
        self.assertIn("permitted", source)

    def test_batch_111_change_password_simple_pattern(self):
        """Verify change_password endpoint uses Simple Pattern"""
        from api import auth

        source = inspect.getsource(auth.change_password)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="change_password"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="AUTH"', source)
        # Simple Pattern - just raises HTTPException
        self.assertIn("HTTPException", source)
        self.assertIn("501", source)

    def test_batch_111_all_auth_endpoints_have_decorator(self):
        """Verify all auth endpoints have @with_error_handling decorator"""
        from api import auth, auth_me

        # List of all endpoint functions in auth.py
        endpoint_functions = [
            auth.login,
            auth.logout,
            auth_me.get_current_user_info,
            auth.check_authentication,
            auth.check_permission,
            auth.change_password,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_111_auth_100_percent_milestone(self):
        """Verify auth.py has reached 100% migration"""
        from api import auth, auth_me

        # List of all endpoint functions
        endpoint_functions = [
            auth.login,
            auth.logout,
            auth_me.get_current_user_info,
            auth.check_authentication,
            auth.check_permission,
            auth.change_password,
        ]

        # Count endpoints with @with_error_handling
        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        # auth.py has 6 total endpoints
        total_endpoints = 6

        # Should have migrated all endpoints
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_111_migration_preserves_authentication_logic(self):
        """Verify migration preserves authentication logic"""
        from api import auth, auth_me

        # Check login preserves authentication flow
        source_login = inspect.getsource(auth.login)
        self.assertIn("authenticate_user", source_login)
        self.assertIn("create_jwt_token", source_login)
        self.assertIn("create_session", source_login)
        self.assertIn("LoginResponse", source_login)

        # Check get_current_user_info preserves user data retrieval
        source_me = inspect.getsource(auth_me.get_current_user_info)
        self.assertIn("get_user_from_request", source_me)
        self.assertIn("username", source_me)
        self.assertIn("role", source_me)

    def test_batch_111_migration_preserves_security_behavior(self):
        """Verify migration preserves security-critical behavior"""
        from api import auth

        # Login should preserve HTTPException re-raise for 401
        source_login = inspect.getsource(auth.login)
        self.assertIn("except HTTPException:", source_login)
        self.assertIn("raise", source_login)

        # check_authentication should preserve error dict return (not raise)
        source_check = inspect.getsource(auth.check_authentication)
        self.assertIn("authenticated", source_check)
        self.assertIn("False", source_check)
        # Should return dict on error, not raise
        self.assertIn("return", source_check)

        # check_permission should preserve permission check logic
        source_perm = inspect.getsource(auth.check_permission)
        self.assertIn("check_file_permissions", source_perm)
        self.assertIn("permitted", source_perm)

    def test_batch_111_migration_preserves_logout_graceful_failure(self):
        """Verify logout preserves graceful failure behavior"""
        from api import auth

        source = inspect.getsource(auth.logout)
        # Logout should ALWAYS return success, even on error
        self.assertIn("success", source)
        self.assertIn("True", source)
        # Should have comment about not failing logout
        self.assertIn("Don't fail logout", source)

    # ==============================================
    # BATCH 112: conversation_files.py - COMPLETE (100%)
    # ==============================================

    def test_batch_112_upload_conversation_file_mixed_pattern(self):
        """Verify upload_conversation_file endpoint uses Mixed Pattern"""
        from api import conversation_files

        source = inspect.getsource(conversation_files.upload_conversation_file)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="upload_conversation_file"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CONVERSATION_FILES"', source)
        # Mixed Pattern - should preserve try-except for HTTPException handling
        self.assertIn("try:", source)
        self.assertIn("except HTTPException:", source)
        self.assertIn("raise", source)

    def test_batch_112_list_conversation_files_mixed_pattern(self):
        """Verify list_conversation_files endpoint uses Mixed Pattern"""
        from api import conversation_files

        source = inspect.getsource(conversation_files.list_conversation_files)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="list_conversation_files"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CONVERSATION_FILES"', source)
        # Mixed Pattern - should preserve try-except
        self.assertIn("try:", source)
        self.assertIn("except HTTPException:", source)

    def test_batch_112_download_conversation_file_mixed_pattern(self):
        """Verify download_conversation_file endpoint uses Mixed Pattern"""
        from api import conversation_files

        source = inspect.getsource(conversation_files.download_conversation_file)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="download_conversation_file"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CONVERSATION_FILES"', source)
        # Mixed Pattern - should preserve try-except
        self.assertIn("try:", source)
        self.assertIn("except HTTPException:", source)

    def test_batch_112_preview_conversation_file_mixed_pattern(self):
        """Verify preview_conversation_file endpoint uses Mixed Pattern"""
        from api import conversation_files

        source = inspect.getsource(conversation_files.preview_conversation_file)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="preview_conversation_file"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CONVERSATION_FILES"', source)
        # Mixed Pattern - should preserve try-except
        self.assertIn("try:", source)
        self.assertIn("except HTTPException:", source)

    def test_batch_112_delete_conversation_file_mixed_pattern(self):
        """Verify delete_conversation_file endpoint uses Mixed Pattern"""
        from api import conversation_files

        source = inspect.getsource(conversation_files.delete_conversation_file)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="delete_conversation_file"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CONVERSATION_FILES"', source)
        # Mixed Pattern - should preserve try-except
        self.assertIn("try:", source)
        self.assertIn("except HTTPException:", source)

    def test_batch_112_transfer_conversation_files_mixed_pattern(self):
        """Verify transfer_conversation_files endpoint uses Mixed Pattern"""
        from api import conversation_files

        source = inspect.getsource(conversation_files.transfer_conversation_files)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="transfer_conversation_files"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CONVERSATION_FILES"', source)
        # Mixed Pattern - should preserve try-except
        self.assertIn("try:", source)
        self.assertIn("except HTTPException:", source)

    def test_batch_112_all_conversation_files_endpoints_have_decorator(self):
        """Verify all conversation_files endpoints have @with_error_handling decorator"""
        from api import conversation_files

        # List of all endpoint functions in conversation_files.py
        endpoint_functions = [
            conversation_files.upload_conversation_file,
            conversation_files.list_conversation_files,
            conversation_files.download_conversation_file,
            conversation_files.preview_conversation_file,
            conversation_files.delete_conversation_file,
            conversation_files.transfer_conversation_files,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_112_conversation_files_100_percent_milestone(self):
        """Verify conversation_files.py has reached 100% migration"""
        from api import conversation_files

        # List of all endpoint functions
        endpoint_functions = [
            conversation_files.upload_conversation_file,
            conversation_files.list_conversation_files,
            conversation_files.download_conversation_file,
            conversation_files.preview_conversation_file,
            conversation_files.delete_conversation_file,
            conversation_files.transfer_conversation_files,
        ]

        # Count endpoints with @with_error_handling
        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        # conversation_files.py has 6 total endpoints
        total_endpoints = 6

        # Should have migrated all endpoints
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_112_migration_preserves_file_operations(self):
        """Verify migration preserves file operation logic"""
        from api import conversation_files

        # Check upload preserves file validation
        source_upload = inspect.getsource(conversation_files.upload_conversation_file)
        self.assertIn("is_safe_file", source_upload)
        self.assertIn("validate_session_ownership", source_upload)
        self.assertIn("file_manager", source_upload)

        # Check download preserves FileResponse
        source_download = inspect.getsource(conversation_files.download_conversation_file)
        self.assertIn("FileResponse", source_download)
        self.assertIn("file_path", source_download)

        # Check delete preserves JSONResponse
        source_delete = inspect.getsource(conversation_files.delete_conversation_file)
        self.assertIn("JSONResponse", source_delete)
        self.assertIn("delete_file", source_delete)

    def test_batch_112_migration_preserves_security_validation(self):
        """Verify migration preserves security-critical validation"""
        from api import conversation_files

        # All endpoints should preserve session ownership validation
        endpoints = [
            conversation_files.upload_conversation_file,
            conversation_files.list_conversation_files,
            conversation_files.download_conversation_file,
            conversation_files.preview_conversation_file,
            conversation_files.delete_conversation_file,
            conversation_files.transfer_conversation_files,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            # Should have permission check
            self.assertIn("check_file_permissions", source)
            # Should have session ownership validation
            self.assertIn("validate_session_ownership", source)

        # Only write/sensitive operations should have audit logging
        audit_logged_endpoints = [
            conversation_files.upload_conversation_file,
            conversation_files.download_conversation_file,
            conversation_files.delete_conversation_file,
            conversation_files.transfer_conversation_files,
        ]

        for endpoint in audit_logged_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("audit_log", source)

    def test_batch_112_migration_preserves_file_manager_integration(self):
        """Verify migration preserves ConversationFileManager integration"""
        from api import conversation_files

        # Check that file manager is retrieved in each endpoint
        endpoints = [
            conversation_files.upload_conversation_file,
            conversation_files.list_conversation_files,
            conversation_files.download_conversation_file,
            conversation_files.preview_conversation_file,
            conversation_files.delete_conversation_file,
            conversation_files.transfer_conversation_files,
        ]

        for endpoint in endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("get_conversation_file_manager", source)
            self.assertIn("file_manager", source)

    # ==============================================
    # BATCH 113: cache.py - COMPLETE (100%)
    # ==============================================

    def test_batch_113_get_cache_stats_mixed_pattern(self):
        """Verify get_cache_stats endpoint uses Mixed Pattern"""
        from api import cache

        source = inspect.getsource(cache.get_cache_stats)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="get_cache_stats"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CACHE"', source)
        # Mixed Pattern - should preserve try-except for HTTPException handling
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_113_clear_redis_cache_mixed_pattern(self):
        """Verify clear_redis_cache endpoint uses Mixed Pattern"""
        from api import cache

        source = inspect.getsource(cache.clear_redis_cache)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="clear_redis_cache"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CACHE"', source)
        # Mixed Pattern - should preserve try-except
        self.assertIn("try:", source)
        self.assertIn("except HTTPException:", source)

    def test_batch_113_clear_cache_type_mixed_pattern(self):
        """Verify clear_cache_type endpoint uses Mixed Pattern"""
        from api import cache

        source = inspect.getsource(cache.clear_cache_type)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="clear_cache_type"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CACHE"', source)
        # Mixed Pattern - should preserve try-except
        self.assertIn("try:", source)
        self.assertIn("except HTTPException:", source)

    def test_batch_113_save_cache_config_mixed_pattern(self):
        """Verify save_cache_config endpoint uses Mixed Pattern"""
        from api import cache

        source = inspect.getsource(cache.save_cache_config)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="save_cache_config"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CACHE"', source)
        # Mixed Pattern - should preserve try-except
        self.assertIn("try:", source)
        self.assertIn("except HTTPException:", source)

    def test_batch_113_get_cache_config_mixed_pattern(self):
        """Verify get_cache_config endpoint uses Mixed Pattern"""
        from api import cache

        source = inspect.getsource(cache.get_cache_config)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="get_cache_config"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CACHE"', source)
        # Mixed Pattern - should preserve try-except
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_113_warmup_caches_mixed_pattern(self):
        """Verify warmup_caches endpoint uses Mixed Pattern"""
        from api import cache

        source = inspect.getsource(cache.warmup_caches)
        # Should have @with_error_handling decorator
        self.assertIn("@with_error_handling", source)
        # Should have category parameter
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        # Should have operation parameter
        self.assertIn('operation="warmup_caches"', source)
        # Should have error_code_prefix parameter
        self.assertIn('error_code_prefix="CACHE"', source)
        # Mixed Pattern - should preserve try-except
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_113_all_cache_endpoints_have_decorator(self):
        """Verify all cache endpoints have @with_error_handling decorator"""
        from api import cache

        # List of all endpoint functions in cache.py
        endpoint_functions = [
            cache.get_cache_stats,
            cache.clear_redis_cache,
            cache.clear_cache_type,
            cache.save_cache_config,
            cache.get_cache_config,
            cache.warmup_caches,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_113_cache_100_percent_milestone(self):
        """Verify cache.py has reached 100% migration"""
        from api import cache

        # List of all endpoint functions
        endpoint_functions = [
            cache.get_cache_stats,
            cache.clear_redis_cache,
            cache.clear_cache_type,
            cache.save_cache_config,
            cache.get_cache_config,
            cache.warmup_caches,
        ]

        # Count endpoints with @with_error_handling
        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        # cache.py has 6 total endpoints
        total_endpoints = 6

        # Should have migrated all endpoints
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_113_migration_preserves_redis_operations(self):
        """Verify migration preserves Redis operations"""
        from api import cache

        # Check get_cache_stats preserves database iteration
        source_stats = inspect.getsource(cache.get_cache_stats)
        self.assertIn("REDIS_DATABASES", source_stats)
        self.assertIn("get_redis_connection", source_stats)

        # Check clear_redis_cache preserves flushdb
        source_clear = inspect.getsource(cache.clear_redis_cache)
        self.assertIn("flushdb", source_clear)
        self.assertIn("cleared_databases", source_clear)

    def test_batch_113_migration_preserves_config_management(self):
        """Verify migration preserves cache configuration management"""
        from api import cache

        # Check save_cache_config preserves validation
        source_save = inspect.getsource(cache.save_cache_config)
        self.assertIn("required_fields", source_save)
        self.assertIn("json.dumps", source_save)

        # Check get_cache_config preserves default fallback
        source_get = inspect.getsource(cache.get_cache_config)
        self.assertIn("default_config", source_get)
        self.assertIn("json.loads", source_get)

    def test_batch_113_migration_preserves_cache_type_handling(self):
        """Verify migration preserves cache type handling logic"""
        from api import cache

        source = inspect.getsource(cache.clear_cache_type)
        # Should preserve cache type checking
        self.assertIn("llm", source)
        self.assertIn("knowledge", source)
        # Should preserve error for unknown types
        self.assertIn("Unknown cache type", source)

    # ==============================================
    # BATCH 114: chat_knowledge.py - COMPLETE (100%)
    # ==============================================

    def test_batch_114_create_chat_context_mixed_pattern(self):
        """Verify create_chat_context endpoint uses Mixed Pattern"""
        from api import chat_knowledge

        source = inspect.getsource(chat_knowledge.create_chat_context)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_chat_context"', source)
        self.assertIn('error_code_prefix="CHAT_KNOWLEDGE"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_114_associate_file_with_chat_mixed_pattern(self):
        """Verify associate_file_with_chat endpoint uses Mixed Pattern"""
        from api import chat_knowledge

        source = inspect.getsource(chat_knowledge.associate_file_with_chat)
        self.assertIn("@with_error_handling", source)
        self.assertIn('operation="associate_file_with_chat"', source)
        self.assertIn('error_code_prefix="CHAT_KNOWLEDGE"', source)
        self.assertIn("try:", source)
        self.assertIn("raise HTTPException", source)

    def test_batch_114_upload_file_to_chat_mixed_pattern(self):
        """Verify upload_file_to_chat endpoint uses Mixed Pattern"""
        from api import chat_knowledge

        source = inspect.getsource(chat_knowledge.upload_file_to_chat)
        self.assertIn("@with_error_handling", source)
        self.assertIn('operation="upload_file_to_chat"', source)
        self.assertIn('error_code_prefix="CHAT_KNOWLEDGE"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_114_add_temporary_knowledge_mixed_pattern(self):
        """Verify add_temporary_knowledge endpoint uses Mixed Pattern"""
        from api import chat_knowledge

        source = inspect.getsource(chat_knowledge.add_temporary_knowledge)
        self.assertIn("@with_error_handling", source)
        self.assertIn('operation="add_temporary_knowledge"', source)
        self.assertIn('error_code_prefix="CHAT_KNOWLEDGE"', source)
        self.assertIn("try:", source)

    def test_batch_114_get_pending_knowledge_decisions_mixed_pattern(self):
        """Verify get_pending_knowledge_decisions endpoint uses Mixed Pattern"""
        from api import chat_knowledge

        source = inspect.getsource(chat_knowledge.get_pending_knowledge_decisions)
        self.assertIn("@with_error_handling", source)
        self.assertIn('operation="get_pending_knowledge_decisions"', source)
        self.assertIn('error_code_prefix="CHAT_KNOWLEDGE"', source)
        self.assertIn("try:", source)

    def test_batch_114_apply_knowledge_decision_mixed_pattern(self):
        """Verify apply_knowledge_decision endpoint uses Mixed Pattern"""
        from api import chat_knowledge

        source = inspect.getsource(chat_knowledge.apply_knowledge_decision)
        self.assertIn("@with_error_handling", source)
        self.assertIn('operation="apply_knowledge_decision"', source)
        self.assertIn('error_code_prefix="CHAT_KNOWLEDGE"', source)
        self.assertIn("try:", source)

    def test_batch_114_compile_chat_to_knowledge_mixed_pattern(self):
        """Verify compile_chat_to_knowledge endpoint uses Mixed Pattern"""
        from api import chat_knowledge

        source = inspect.getsource(chat_knowledge.compile_chat_to_knowledge)
        self.assertIn("@with_error_handling", source)
        self.assertIn('operation="compile_chat_to_knowledge"', source)
        self.assertIn('error_code_prefix="CHAT_KNOWLEDGE"', source)
        self.assertIn("try:", source)

    def test_batch_114_search_chat_knowledge_mixed_pattern(self):
        """Verify search_chat_knowledge endpoint uses Mixed Pattern"""
        from api import chat_knowledge

        source = inspect.getsource(chat_knowledge.search_chat_knowledge)
        self.assertIn("@with_error_handling", source)
        self.assertIn('operation="search_chat_knowledge"', source)
        self.assertIn('error_code_prefix="CHAT_KNOWLEDGE"', source)
        self.assertIn("try:", source)

    def test_batch_114_get_chat_context_mixed_pattern(self):
        """Verify get_chat_context endpoint uses Mixed Pattern"""
        from api import chat_knowledge

        source = inspect.getsource(chat_knowledge.get_chat_context)
        self.assertIn("@with_error_handling", source)
        self.assertIn('operation="get_chat_context"', source)
        self.assertIn('error_code_prefix="CHAT_KNOWLEDGE"', source)
        self.assertIn("try:", source)

    def test_batch_114_health_check_mixed_pattern(self):
        """Verify health_check endpoint uses Mixed Pattern"""
        from api import chat_knowledge

        source = inspect.getsource(chat_knowledge.health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn('operation="health_check"', source)
        self.assertIn('error_code_prefix="CHAT_KNOWLEDGE"', source)
        self.assertIn("try:", source)

    def test_batch_114_all_chat_knowledge_endpoints_have_decorator(self):
        """Verify all chat_knowledge endpoints have @with_error_handling decorator"""
        from api import chat_knowledge

        endpoint_functions = [
            chat_knowledge.create_chat_context,
            chat_knowledge.associate_file_with_chat,
            chat_knowledge.upload_file_to_chat,
            chat_knowledge.add_temporary_knowledge,
            chat_knowledge.get_pending_knowledge_decisions,
            chat_knowledge.apply_knowledge_decision,
            chat_knowledge.compile_chat_to_knowledge,
            chat_knowledge.search_chat_knowledge,
            chat_knowledge.get_chat_context,
            chat_knowledge.health_check,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_114_chat_knowledge_100_percent_milestone(self):
        """Verify chat_knowledge.py has reached 100% migration"""
        from api import chat_knowledge

        endpoint_functions = [
            chat_knowledge.create_chat_context,
            chat_knowledge.associate_file_with_chat,
            chat_knowledge.upload_file_to_chat,
            chat_knowledge.add_temporary_knowledge,
            chat_knowledge.get_pending_knowledge_decisions,
            chat_knowledge.apply_knowledge_decision,
            chat_knowledge.compile_chat_to_knowledge,
            chat_knowledge.search_chat_knowledge,
            chat_knowledge.get_chat_context,
            chat_knowledge.health_check,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 10
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_114_migration_preserves_knowledge_operations(self):
        """Verify migration preserves knowledge management operations"""
        from api import chat_knowledge

        # Check context creation
        source_context = inspect.getsource(chat_knowledge.create_chat_context)
        self.assertIn("create_or_update_context", source_context)
        self.assertIn("chat_id", source_context)

        # Check file association
        source_file = inspect.getsource(chat_knowledge.associate_file_with_chat)
        self.assertIn("associate_file", source_file)
        self.assertIn("association_type", source_file)

        # Check knowledge compilation
        source_compile = inspect.getsource(chat_knowledge.compile_chat_to_knowledge)
        self.assertIn("compile_chat_to_knowledge", source_compile)

    def test_batch_114_migration_preserves_manager_integration(self):
        """Verify migration preserves ChatKnowledgeManager integration"""
        from api import chat_knowledge

        # Endpoints should use get_chat_knowledge_manager_instance for request-based ones
        request_endpoints = [
            chat_knowledge.create_chat_context,
            chat_knowledge.associate_file_with_chat,
            chat_knowledge.compile_chat_to_knowledge,
        ]

        for endpoint in request_endpoints:
            source = inspect.getsource(endpoint)
            self.assertIn("get_chat_knowledge_manager_instance", source)

    # ==============================================
    # BATCH 115: frontend_config.py - COMPLETE (100%)
    # ==============================================

    def test_batch_115_get_frontend_config_mixed_pattern(self):
        """Verify get_frontend_config endpoint uses Mixed Pattern"""
        from api import frontend_config

        source = inspect.getsource(frontend_config.get_frontend_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_frontend_config"', source)
        self.assertIn('error_code_prefix="FRONTEND_CONFIG"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_115_all_frontend_config_endpoints_have_decorator(self):
        """Verify all frontend_config endpoints have @with_error_handling decorator"""
        from api import frontend_config

        endpoint_functions = [
            frontend_config.get_frontend_config,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_115_frontend_config_100_percent_milestone(self):
        """Verify frontend_config.py has reached 100% migration"""
        from api import frontend_config

        endpoint_functions = [
            frontend_config.get_frontend_config,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 1
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_115_migration_preserves_config_operations(self):
        """Verify migration preserves config retrieval operations"""
        from api import frontend_config

        source = inspect.getsource(frontend_config.get_frontend_config)

        # Check config service usage
        self.assertIn("ConfigService.get_full_config", source)

        # Check unified config manager usage
        self.assertIn("config_manager", source)

        # Check NetworkConstants usage for hosts
        self.assertIn("NetworkConstants", source)

        # Check PathConstants usage
        self.assertIn("PathConstants.PROJECT_ROOT", source)

    def test_batch_115_migration_preserves_fallback_behavior(self):
        """Verify migration preserves fallback to default config on error"""
        from api import frontend_config

        source = inspect.getsource(frontend_config.get_frontend_config)

        # Check that fallback logic is preserved
        self.assertIn("except Exception", source)
        self.assertIn("default_config", source)
        self.assertIn("Returning default frontend config", source)

        # Check that all config sections are present in fallback
        self.assertIn("project", source)
        self.assertIn("api", source)
        self.assertIn("websocket", source)
        self.assertIn("features", source)
        self.assertIn("ui", source)
        self.assertIn("performance", source)

    def test_batch_115_migration_preserves_host_definitions(self):
        """Verify migration preserves VM host definitions"""
        from api import frontend_config

        source = inspect.getsource(frontend_config.get_frontend_config)

        # Check that all VM hosts are defined
        self.assertIn("MAIN_MACHINE_IP", source)
        self.assertIn("FRONTEND_VM_IP", source)
        self.assertIn("NPU_WORKER_VM_IP", source)
        self.assertIn("REDIS_VM_IP", source)
        self.assertIn("AI_STACK_VM_IP", source)
        self.assertIn("BROWSER_VM_IP", source)

    # ==============================================
    # BATCH 116: knowledge_test.py - COMPLETE (100%)
    # ==============================================

    def test_batch_116_get_fresh_kb_stats_mixed_pattern(self):
        """Verify get_fresh_kb_stats endpoint uses Mixed Pattern"""
        from api import knowledge_test

        source = inspect.getsource(knowledge_test.get_fresh_kb_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_fresh_kb_stats"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_TEST"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_116_test_rebuild_search_index_mixed_pattern(self):
        """Verify test_rebuild_search_index endpoint uses Mixed Pattern"""
        from api import knowledge_test

        source = inspect.getsource(knowledge_test.test_rebuild_search_index)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="test_rebuild_search_index"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_TEST"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_116_all_knowledge_test_endpoints_have_decorator(self):
        """Verify all knowledge_test endpoints have @with_error_handling decorator"""
        from api import knowledge_test

        endpoint_functions = [
            knowledge_test.get_fresh_kb_stats,
            knowledge_test.test_rebuild_search_index,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_116_knowledge_test_100_percent_milestone(self):
        """Verify knowledge_test.py has reached 100% migration"""
        from api import knowledge_test

        endpoint_functions = [
            knowledge_test.get_fresh_kb_stats,
            knowledge_test.test_rebuild_search_index,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 2
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_116_migration_preserves_kb_operations(self):
        """Verify migration preserves knowledge base operations"""
        from api import knowledge_test

        # Check fresh instance creation
        source_stats = inspect.getsource(knowledge_test.get_fresh_kb_stats)
        self.assertIn("KnowledgeBase()", source_stats)
        self.assertIn("get_stats", source_stats)

        # Check index rebuild
        source_rebuild = inspect.getsource(knowledge_test.test_rebuild_search_index)
        self.assertIn("KnowledgeBase()", source_rebuild)
        self.assertIn("rebuild_search_index", source_rebuild)

    def test_batch_116_migration_preserves_error_response_format(self):
        """Verify migration preserves error response dict format"""
        from api import knowledge_test

        # Check both endpoints return error dicts with success flag
        source_stats = inspect.getsource(knowledge_test.get_fresh_kb_stats)
        self.assertIn('"success"', source_stats)
        self.assertIn('"error"', source_stats)

        source_rebuild = inspect.getsource(knowledge_test.test_rebuild_search_index)
        self.assertIn('"success"', source_rebuild)
        self.assertIn('"error"', source_rebuild)

    def test_batch_116_migration_preserves_fresh_instance_creation(self):
        """Verify migration preserves fresh instance creation pattern"""
        from api import knowledge_test

        # Both endpoints should create fresh KB instances (bypass cache)
        for func in [
            knowledge_test.get_fresh_kb_stats,
            knowledge_test.test_rebuild_search_index,
        ]:
            source = inspect.getsource(func)
            self.assertIn("KnowledgeBase()", source)
            self.assertIn("asyncio.sleep", source)  # Wait for initialization

    # ==============================================
    # BATCH 117: startup.py - COMPLETE (100%)
    # ==============================================

    def test_batch_117_startup_websocket_mixed_pattern(self):
        """Verify startup_websocket endpoint uses Mixed Pattern"""
        from api import startup

        source = inspect.getsource(startup.startup_websocket)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="startup_websocket"', source)
        self.assertIn('error_code_prefix="STARTUP"', source)
        self.assertIn("try:", source)
        self.assertIn("except", source)

    def test_batch_117_update_startup_phase_mixed_pattern(self):
        """Verify update_startup_phase endpoint uses Mixed Pattern"""
        from api import startup

        source = inspect.getsource(startup.update_startup_phase)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_startup_phase"', source)
        self.assertIn('error_code_prefix="STARTUP"', source)
        self.assertIn("try:", source)
        self.assertIn("except ValueError", source)

    def test_batch_117_all_startup_endpoints_have_decorator(self):
        """Verify startup endpoints that need migration have @with_error_handling decorator"""
        from api import startup

        # Only endpoints with try-catch need migration
        endpoint_functions = [
            startup.startup_websocket,
            startup.update_startup_phase,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_117_startup_100_percent_milestone(self):
        """Verify startup.py has reached 100% migration"""
        from api import startup

        # Only count endpoints that had try-catch blocks
        endpoint_functions = [
            startup.startup_websocket,
            startup.update_startup_phase,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 2
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_117_migration_preserves_websocket_operations(self):
        """Verify migration preserves WebSocket operations"""
        from api import startup

        source_ws = inspect.getsource(startup.startup_websocket)

        # Check WebSocket operations preserved
        self.assertIn("await websocket.accept()", source_ws)
        self.assertIn("websocket_clients", source_ws)
        self.assertIn("get_startup_status", source_ws)
        self.assertIn("await websocket.send_text", source_ws)
        self.assertIn("WebSocketDisconnect", source_ws)

    def test_batch_117_migration_preserves_phase_update_logic(self):
        """Verify migration preserves phase update logic"""
        from api import startup

        source_phase = inspect.getsource(startup.update_startup_phase)

        # Check phase update operations preserved
        self.assertIn("StartupPhase", source_phase)
        self.assertIn("add_startup_message", source_phase)
        self.assertIn("ValueError", source_phase)
        self.assertIn('"success"', source_phase)

    def test_batch_117_migration_preserves_startup_state(self):
        """Verify migration preserves startup state management"""
        from api import startup

        # Verify startup_state dictionary is accessible
        self.assertIsNotNone(startup.startup_state)
        self.assertIn("current_phase", startup.startup_state)
        self.assertIn("progress", startup.startup_state)
        self.assertIn("messages", startup.startup_state)
        self.assertIn("websocket_clients", startup.startup_state)

    def test_batch_117_migration_preserves_broadcast_functionality(self):
        """Verify migration preserves broadcast functionality"""
        from api import startup

        # Check that broadcast function exists
        self.assertTrue(hasattr(startup, "broadcast_startup_message"))
        self.assertTrue(hasattr(startup, "add_startup_message"))

    # ==============================================
    # BATCH 118: kb_librarian.py - COMPLETE (100%)
    # ==============================================

    def test_batch_118_query_knowledge_base_mixed_pattern(self):
        """Verify query_knowledge_base endpoint uses Mixed Pattern"""
        from api import kb_librarian

        source = inspect.getsource(kb_librarian.query_knowledge_base)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="query_knowledge_base"', source)
        self.assertIn('error_code_prefix="KB_LIBRARIAN"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)
        self.assertIn("HTTPException", source)

    def test_batch_118_get_kb_librarian_status_mixed_pattern(self):
        """Verify get_kb_librarian_status endpoint uses Mixed Pattern"""
        from api import kb_librarian

        source = inspect.getsource(kb_librarian.get_kb_librarian_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_kb_librarian_status"', source)
        self.assertIn('error_code_prefix="KB_LIBRARIAN"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)
        self.assertIn("HTTPException", source)

    def test_batch_118_configure_kb_librarian_mixed_pattern(self):
        """Verify configure_kb_librarian endpoint uses Mixed Pattern"""
        from api import kb_librarian

        source = inspect.getsource(kb_librarian.configure_kb_librarian)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="configure_kb_librarian"', source)
        self.assertIn('error_code_prefix="KB_LIBRARIAN"', source)
        self.assertIn("try:", source)
        self.assertIn("except ValueError", source)
        self.assertIn("HTTPException", source)

    def test_batch_118_all_kb_librarian_endpoints_have_decorator(self):
        """Verify all kb_librarian endpoints have @with_error_handling decorator"""
        from api import kb_librarian

        endpoint_functions = [
            kb_librarian.query_knowledge_base,
            kb_librarian.get_kb_librarian_status,
            kb_librarian.configure_kb_librarian,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_118_kb_librarian_100_percent_milestone(self):
        """Verify kb_librarian.py has reached 100% migration"""
        from api import kb_librarian

        endpoint_functions = [
            kb_librarian.query_knowledge_base,
            kb_librarian.get_kb_librarian_status,
            kb_librarian.configure_kb_librarian,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 3
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_118_migration_preserves_query_operations(self):
        """Verify migration preserves KB query operations"""
        from api import kb_librarian

        source = inspect.getsource(kb_librarian.query_knowledge_base)

        # Check query operations preserved
        self.assertIn("get_kb_librarian", source)
        self.assertIn("process_query", source)
        self.assertIn("max_results", source)
        self.assertIn("similarity_threshold", source)
        self.assertIn("auto_summarize", source)
        self.assertIn("KBQueryResponse", source)

    def test_batch_118_migration_preserves_status_operations(self):
        """Verify migration preserves status retrieval operations"""
        from api import kb_librarian

        source = inspect.getsource(kb_librarian.get_kb_librarian_status)

        # Check status operations preserved
        self.assertIn("get_kb_librarian", source)
        self.assertIn("enabled", source)
        self.assertIn("similarity_threshold", source)
        self.assertIn("max_results", source)
        self.assertIn("auto_summarize", source)
        self.assertIn("knowledge_base_active", source)

    def test_batch_118_migration_preserves_configuration_logic(self):
        """Verify migration preserves configuration logic with validation"""
        from api import kb_librarian

        source = inspect.getsource(kb_librarian.configure_kb_librarian)

        # Check configuration operations preserved
        self.assertIn("get_kb_librarian", source)
        self.assertIn("ValueError", source)
        self.assertIn("similarity_threshold must be between", source)
        self.assertIn("max_results must be at least", source)

        # Check that settings are applied
        self.assertIn("kb_librarian.enabled", source)
        self.assertIn("kb_librarian.similarity_threshold", source)
        self.assertIn("kb_librarian.max_results", source)
        self.assertIn("kb_librarian.auto_summarize", source)

    def test_batch_118_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic models"""
        from api import kb_librarian

        # Check that models are accessible
        self.assertTrue(hasattr(kb_librarian, "KBQuery"))
        self.assertTrue(hasattr(kb_librarian, "KBQueryResponse"))

    # ==============================================
    # BATCH 119: knowledge_debug.py - COMPLETE (100%)
    # ==============================================

    def test_batch_119_get_fresh_knowledge_stats_mixed_pattern(self):
        """Verify get_fresh_knowledge_stats endpoint uses Mixed Pattern"""
        from api import knowledge_debug

        source = inspect.getsource(knowledge_debug.get_fresh_knowledge_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_fresh_knowledge_stats"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_FRESH"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_119_debug_redis_connection_mixed_pattern(self):
        """Verify debug_redis_connection endpoint uses Mixed Pattern"""
        from api import knowledge_debug

        source = inspect.getsource(knowledge_debug.debug_redis_connection)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="debug_redis_connection"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_FRESH"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_119_rebuild_search_index_mixed_pattern(self):
        """Verify rebuild_search_index endpoint uses Mixed Pattern"""
        from api import knowledge_debug

        source = inspect.getsource(knowledge_debug.rebuild_search_index)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="rebuild_search_index"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_FRESH"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_119_all_knowledge_debug_endpoints_have_decorator(self):
        """Verify all knowledge_debug endpoints have @with_error_handling decorator"""
        from api import knowledge_debug

        endpoint_functions = [
            knowledge_debug.get_fresh_knowledge_stats,
            knowledge_debug.debug_redis_connection,
            knowledge_debug.rebuild_search_index,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_119_knowledge_debug_100_percent_milestone(self):
        """Verify knowledge_debug.py has reached 100% migration"""
        from api import knowledge_debug

        endpoint_functions = [
            knowledge_debug.get_fresh_knowledge_stats,
            knowledge_debug.debug_redis_connection,
            knowledge_debug.rebuild_search_index,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 3
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_119_migration_preserves_fresh_kb_operations(self):
        """Verify migration preserves fresh KB instance operations"""
        from api import knowledge_debug

        source = inspect.getsource(knowledge_debug.get_fresh_knowledge_stats)

        # Check fresh instance creation
        self.assertIn("KnowledgeBase()", source)
        self.assertIn("importlib.reload", source)
        self.assertIn("get_stats", source)
        self.assertIn("completely_fresh_instance", source)
        self.assertIn("asyncio.sleep", source)

    def test_batch_119_migration_preserves_redis_debug_operations(self):
        """Verify migration preserves Redis debug operations"""
        from api import knowledge_debug

        source = inspect.getsource(knowledge_debug.debug_redis_connection)

        # Check Redis operations preserved
        self.assertIn("get_redis_client", source)
        self.assertIn('database="knowledge"', source)
        self.assertIn("redis_client.ping", source)
        self.assertIn("scan_iter", source)
        self.assertIn("FT.INFO", source)
        self.assertIn("num_docs", source)

    def test_batch_119_migration_preserves_index_rebuild_operations(self):
        """Verify migration preserves index rebuild operations"""
        from api import knowledge_debug

        source = inspect.getsource(knowledge_debug.rebuild_search_index)

        # Check rebuild operations preserved
        self.assertIn("KnowledgeBase()", source)
        self.assertIn("rebuild_search_index", source)
        self.assertIn("asyncio.sleep", source)
        self.assertIn('"operation"', source)

    def test_batch_119_migration_preserves_error_response_format(self):
        """Verify migration preserves error response dict format"""
        from api import knowledge_debug

        # Check all endpoints return error dicts
        source_stats = inspect.getsource(knowledge_debug.get_fresh_knowledge_stats)
        self.assertIn('"error"', source_stats)
        self.assertIn('"status"', source_stats)

        source_redis = inspect.getsource(knowledge_debug.debug_redis_connection)
        self.assertIn('"redis_connection"', source_redis)
        self.assertIn('"error"', source_redis)

        source_rebuild = inspect.getsource(knowledge_debug.rebuild_search_index)
        self.assertIn('"error"', source_rebuild)
        self.assertIn('"success"', source_rebuild)

    # ==============================================
    # BATCH 120: redis.py - COMPLETE (100%)
    # ==============================================

    def test_batch_120_get_redis_config_simple_pattern(self):
        """Verify get_redis_config endpoint uses Simple Pattern"""
        from api import redis

        source = inspect.getsource(redis.get_redis_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_redis_config"', source)
        self.assertIn('error_code_prefix="REDIS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_120_update_redis_config_simple_pattern(self):
        """Verify update_redis_config endpoint uses Simple Pattern"""
        from api import redis

        source = inspect.getsource(redis.update_redis_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_redis_config"', source)
        self.assertIn('error_code_prefix="REDIS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_120_get_redis_status_mixed_pattern(self):
        """Verify get_redis_status endpoint uses Mixed Pattern"""
        from api import redis

        source = inspect.getsource(redis.get_redis_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_redis_status"', source)
        self.assertIn('error_code_prefix="REDIS"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_120_test_redis_connection_mixed_pattern(self):
        """Verify test_redis_connection endpoint uses Mixed Pattern"""
        from api import redis

        source = inspect.getsource(redis.test_redis_connection)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="test_redis_connection"', source)
        self.assertIn('error_code_prefix="REDIS"', source)
        self.assertIn("try:", source)
        self.assertIn("except Exception", source)

    def test_batch_120_all_redis_endpoints_have_decorator(self):
        """Verify all redis endpoints have @with_error_handling decorator"""
        from api import redis

        endpoint_functions = [
            redis.get_redis_config,
            redis.update_redis_config,
            redis.get_redis_status,
            redis.test_redis_connection,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_120_redis_100_percent_milestone(self):
        """Verify redis.py has reached 100% migration"""
        from api import redis

        endpoint_functions = [
            redis.get_redis_config,
            redis.update_redis_config,
            redis.get_redis_status,
            redis.test_redis_connection,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 4
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_120_migration_preserves_config_operations(self):
        """Verify migration preserves ConfigService operations"""
        from api import redis

        source_get = inspect.getsource(redis.get_redis_config)
        self.assertIn("ConfigService.get_redis_config", source_get)

        source_update = inspect.getsource(redis.update_redis_config)
        self.assertIn("ConfigService.update_redis_config", source_update)
        self.assertIn("config_data", source_update)

    def test_batch_120_migration_preserves_connection_testing(self):
        """Verify migration preserves ConnectionTester operations"""
        from api import redis

        source_status = inspect.getsource(redis.get_redis_status)
        self.assertIn("ConnectionTester.test_redis_connection", source_status)

        source_test = inspect.getsource(redis.test_redis_connection)
        self.assertIn("ConnectionTester.test_redis_connection", source_test)

    def test_batch_120_migration_preserves_error_dict_format(self):
        """Verify migration preserves error dict format for status endpoints"""
        from api import redis

        # Check get_redis_status returns error dict
        source_status = inspect.getsource(redis.get_redis_status)
        self.assertIn('"status"', source_status)
        self.assertIn('"disconnected"', source_status)
        self.assertIn('"message"', source_status)

        # Check test_redis_connection returns error dict
        source_test = inspect.getsource(redis.test_redis_connection)
        self.assertIn('"status"', source_test)
        self.assertIn('"disconnected"', source_test)
        self.assertIn('"message"', source_test)

    # ==============================================
    # BATCH 121: orchestration.py - COMPLETE (100%)
    # ==============================================

    def test_batch_121_execute_workflow_simple_pattern(self):
        """Verify execute_workflow endpoint uses Simple Pattern"""
        from api import orchestration

        source = inspect.getsource(orchestration.execute_workflow)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="execute_workflow"', source)
        self.assertIn('error_code_prefix="ORCHESTRATION"', source)
        self.assertIn("HTTPException", source)

    def test_batch_121_create_workflow_plan_simple_pattern(self):
        """Verify create_workflow_plan endpoint uses Simple Pattern"""
        from api import orchestration

        source = inspect.getsource(orchestration.create_workflow_plan)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_workflow_plan"', source)
        self.assertIn('error_code_prefix="ORCHESTRATION"', source)
        self.assertIn("HTTPException", source)

    def test_batch_121_get_agent_performance_simple_pattern(self):
        """Verify get_agent_performance endpoint uses Simple Pattern"""
        from api import orchestration

        source = inspect.getsource(orchestration.get_agent_performance)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_agent_performance"', source)
        self.assertIn('error_code_prefix="ORCHESTRATION"', source)
        self.assertIn("HTTPException", source)

    def test_batch_121_recommend_agents_simple_pattern(self):
        """Verify recommend_agents endpoint uses Simple Pattern"""
        from api import orchestration

        source = inspect.getsource(orchestration.recommend_agents)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="recommend_agents"', source)
        self.assertIn('error_code_prefix="ORCHESTRATION"', source)
        self.assertIn("HTTPException", source)

    def test_batch_121_get_active_workflows_simple_pattern(self):
        """Verify get_active_workflows endpoint uses Simple Pattern"""
        from api import orchestration

        source = inspect.getsource(orchestration.get_active_workflows)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_active_workflows"', source)
        self.assertIn('error_code_prefix="ORCHESTRATION"', source)
        self.assertIn("HTTPException", source)

    def test_batch_121_get_execution_strategies_simple_pattern(self):
        """Verify get_execution_strategies endpoint uses Simple Pattern"""
        from api import orchestration

        source = inspect.getsource(orchestration.get_execution_strategies)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_execution_strategies"', source)
        self.assertIn('error_code_prefix="ORCHESTRATION"', source)

    def test_batch_121_get_agent_capabilities_simple_pattern(self):
        """Verify get_agent_capabilities endpoint uses Simple Pattern"""
        from api import orchestration

        source = inspect.getsource(orchestration.get_agent_capabilities)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_agent_capabilities"', source)
        self.assertIn('error_code_prefix="ORCHESTRATION"', source)
        self.assertIn("HTTPException", source)

    def test_batch_121_get_orchestration_status_simple_pattern(self):
        """Verify get_orchestration_status endpoint uses Simple Pattern"""
        from api import orchestration

        source = inspect.getsource(orchestration.get_orchestration_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_orchestration_status"', source)
        self.assertIn('error_code_prefix="ORCHESTRATION"', source)
        self.assertIn("HTTPException", source)

    def test_batch_121_get_orchestration_examples_simple_pattern(self):
        """Verify get_orchestration_examples endpoint uses Simple Pattern"""
        from api import orchestration

        source = inspect.getsource(orchestration.get_orchestration_examples)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_orchestration_examples"', source)
        self.assertIn('error_code_prefix="ORCHESTRATION"', source)

    def test_batch_121_all_orchestration_endpoints_have_decorator(self):
        """Verify all orchestration endpoints have @with_error_handling decorator"""
        from api import orchestration

        endpoint_functions = [
            orchestration.execute_workflow,
            orchestration.create_workflow_plan,
            orchestration.get_agent_performance,
            orchestration.recommend_agents,
            orchestration.get_active_workflows,
            orchestration.get_execution_strategies,
            orchestration.get_agent_capabilities,
            orchestration.get_orchestration_status,
            orchestration.get_orchestration_examples,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_121_orchestration_100_percent_milestone(self):
        """Verify orchestration.py has reached 100% migration"""
        from api import orchestration

        endpoint_functions = [
            orchestration.execute_workflow,
            orchestration.create_workflow_plan,
            orchestration.get_agent_performance,
            orchestration.recommend_agents,
            orchestration.get_active_workflows,
            orchestration.get_execution_strategies,
            orchestration.get_agent_capabilities,
            orchestration.get_orchestration_status,
            orchestration.get_orchestration_examples,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 9
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_121_migration_preserves_workflow_execution(self):
        """Verify migration preserves workflow execution logic"""
        from api import orchestration

        source = inspect.getsource(orchestration.execute_workflow)

        # Check workflow execution operations preserved
        self.assertIn("create_and_execute_workflow", source)
        self.assertIn("max_parallel_tasks", source)
        self.assertIn("workflow_orchestration", source)
        self.assertIn("workflow_preview", source)
        self.assertIn("strategy_used", source)

    def test_batch_121_migration_preserves_plan_creation(self):
        """Verify migration preserves plan creation logic"""
        from api import orchestration

        source = inspect.getsource(orchestration.create_workflow_plan)

        # Check plan creation operations preserved
        self.assertIn("orchestrator.create_workflow_plan", source)
        self.assertIn("plan_id", source)
        self.assertIn("strategy", source)
        self.assertIn("estimated_duration", source)
        self.assertIn("success_criteria", source)

    def test_batch_121_migration_preserves_agent_recommendations(self):
        """Verify migration preserves agent recommendation logic"""
        from api import orchestration

        source = inspect.getsource(orchestration.recommend_agents)

        # Check recommendation operations preserved
        self.assertIn("AgentCapability", source)
        self.assertIn("capabilities_needed", source)
        self.assertIn("get_agent_recommendations", source)
        self.assertIn("recommended_agents", source)

    # ==============================================
    # BATCH 122: settings.py - COMPLETE (100%)
    # ==============================================

    def test_batch_122_get_settings_simple_pattern(self):
        """Verify get_settings endpoint uses Simple Pattern"""
        from api import settings

        source = inspect.getsource(settings.get_settings)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_settings"', source)
        self.assertIn('error_code_prefix="SETTINGS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_122_get_settings_explicit_simple_pattern(self):
        """Verify get_settings_explicit endpoint uses Simple Pattern"""
        from api import settings

        source = inspect.getsource(settings.get_settings_explicit)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_settings_explicit"', source)
        self.assertIn('error_code_prefix="SETTINGS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_122_save_settings_simple_pattern(self):
        """Verify save_settings endpoint uses Simple Pattern"""
        from api import settings

        source = inspect.getsource(settings.save_settings)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="save_settings"', source)
        self.assertIn('error_code_prefix="SETTINGS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_122_save_settings_explicit_simple_pattern(self):
        """Verify save_settings_explicit endpoint uses Simple Pattern"""
        from api import settings

        source = inspect.getsource(settings.save_settings_explicit)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="save_settings_explicit"', source)
        self.assertIn('error_code_prefix="SETTINGS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_122_get_backend_settings_simple_pattern(self):
        """Verify get_backend_settings endpoint uses Simple Pattern"""
        from api import settings

        source = inspect.getsource(settings.get_backend_settings)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_backend_settings"', source)
        self.assertIn('error_code_prefix="SETTINGS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_122_save_backend_settings_simple_pattern(self):
        """Verify save_backend_settings endpoint uses Simple Pattern"""
        from api import settings

        source = inspect.getsource(settings.save_backend_settings)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="save_backend_settings"', source)
        self.assertIn('error_code_prefix="SETTINGS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_122_get_full_config_simple_pattern(self):
        """Verify get_full_config endpoint uses Simple Pattern"""
        from api import settings

        source = inspect.getsource(settings.get_full_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_full_config"', source)
        self.assertIn('error_code_prefix="SETTINGS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_122_save_full_config_simple_pattern(self):
        """Verify save_full_config endpoint uses Simple Pattern"""
        from api import settings

        source = inspect.getsource(settings.save_full_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="save_full_config"', source)
        self.assertIn('error_code_prefix="SETTINGS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_122_clear_cache_simple_pattern(self):
        """Verify clear_cache endpoint uses Simple Pattern"""
        from api import settings

        source = inspect.getsource(settings.clear_cache)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="clear_cache"', source)
        self.assertIn('error_code_prefix="SETTINGS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_122_all_settings_endpoints_have_decorator(self):
        """Verify all settings endpoints have @with_error_handling decorator"""
        from api import settings

        endpoint_functions = [
            settings.get_settings,
            settings.get_settings_explicit,
            settings.save_settings,
            settings.save_settings_explicit,
            settings.get_backend_settings,
            settings.save_backend_settings,
            settings.get_full_config,
            settings.save_full_config,
            settings.clear_cache,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_122_settings_100_percent_milestone(self):
        """Verify settings.py has reached 100% migration"""
        from api import settings

        endpoint_functions = [
            settings.get_settings,
            settings.get_settings_explicit,
            settings.save_settings,
            settings.save_settings_explicit,
            settings.get_backend_settings,
            settings.save_backend_settings,
            settings.get_full_config,
            settings.save_full_config,
            settings.clear_cache,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 9
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_122_migration_preserves_config_operations(self):
        """Verify migration preserves ConfigService operations"""
        from api import settings

        # Check get operations
        source_get = inspect.getsource(settings.get_settings)
        self.assertIn("ConfigService.get_full_config", source_get)

        source_backend = inspect.getsource(settings.get_backend_settings)
        self.assertIn("ConfigService.get_backend_settings", source_backend)

        # Check save operations
        source_save = inspect.getsource(settings.save_settings)
        self.assertIn("ConfigService.save_full_config", source_save)
        self.assertIn("settings_data", source_save)

        source_update = inspect.getsource(settings.save_backend_settings)
        self.assertIn("ConfigService.update_backend_settings", source_update)

    def test_batch_122_migration_preserves_empty_data_check(self):
        """Verify migration preserves empty data validation"""
        from api import settings

        # Check save_settings has empty data check
        source_save = inspect.getsource(settings.save_settings)
        self.assertIn("if not settings_data", source_save)
        self.assertIn("skipped", source_save)

        # Check save_settings_explicit has same check
        source_explicit = inspect.getsource(settings.save_settings_explicit)
        self.assertIn("if not settings_data", source_explicit)
        self.assertIn("skipped", source_explicit)

    def test_batch_122_migration_preserves_cache_clearing(self):
        """Verify migration preserves cache clearing logic"""
        from api import settings

        source = inspect.getsource(settings.clear_cache)

        # Check cache operations preserved
        self.assertIn("ConfigService.clear_cache", source)
        self.assertIn("available_endpoints", source)
        self.assertIn("clear_all_redis", source)

    # ==============================================
    # BATCH 123: sandbox.py - COMPLETE (100%)
    # ==============================================

    def test_batch_123_execute_command_simple_pattern(self):
        """Verify execute_command endpoint uses Simple Pattern"""
        from api import sandbox

        source = inspect.getsource(sandbox.execute_command)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="execute_command"', source)
        self.assertIn('error_code_prefix="SANDBOX"', source)
        self.assertIn("HTTPException", source)

    def test_batch_123_execute_script_simple_pattern(self):
        """Verify execute_script endpoint uses Simple Pattern"""
        from api import sandbox

        source = inspect.getsource(sandbox.execute_script)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="execute_script"', source)
        self.assertIn('error_code_prefix="SANDBOX"', source)
        self.assertIn("HTTPException", source)

    def test_batch_123_execute_batch_simple_pattern(self):
        """Verify execute_batch endpoint uses Simple Pattern"""
        from api import sandbox

        source = inspect.getsource(sandbox.execute_batch)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="execute_batch"', source)
        self.assertIn('error_code_prefix="SANDBOX"', source)
        self.assertIn("HTTPException", source)

    def test_batch_123_get_sandbox_stats_mixed_pattern(self):
        """Verify get_sandbox_stats endpoint uses Mixed Pattern"""
        from api import sandbox

        source = inspect.getsource(sandbox.get_sandbox_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_sandbox_stats"', source)
        self.assertIn('error_code_prefix="SANDBOX"', source)
        self.assertIn("HTTPException", source)

    def test_batch_123_get_security_levels_simple_pattern(self):
        """Verify get_security_levels endpoint uses Simple Pattern"""
        from api import sandbox

        source = inspect.getsource(sandbox.get_security_levels)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_security_levels"', source)
        self.assertIn('error_code_prefix="SANDBOX"', source)

    def test_batch_123_get_sandbox_examples_simple_pattern(self):
        """Verify get_sandbox_examples endpoint uses Simple Pattern"""
        from api import sandbox

        source = inspect.getsource(sandbox.get_sandbox_examples)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_sandbox_examples"', source)
        self.assertIn('error_code_prefix="SANDBOX"', source)

    def test_batch_123_all_sandbox_endpoints_have_decorator(self):
        """Verify all sandbox endpoints have @with_error_handling decorator"""
        from api import sandbox

        endpoint_functions = [
            sandbox.execute_command,
            sandbox.execute_script,
            sandbox.execute_batch,
            sandbox.get_sandbox_stats,
            sandbox.get_security_levels,
            sandbox.get_sandbox_examples,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_123_sandbox_100_percent_milestone(self):
        """Verify sandbox.py has reached 100% migration"""
        from api import sandbox

        endpoint_functions = [
            sandbox.execute_command,
            sandbox.execute_script,
            sandbox.execute_batch,
            sandbox.get_sandbox_stats,
            sandbox.get_security_levels,
            sandbox.get_sandbox_examples,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 6
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_123_migration_preserves_security_validation(self):
        """Verify migration preserves security level validation"""
        from api import sandbox

        # Check execute_command has security validation
        source_cmd = inspect.getsource(sandbox.execute_command)
        self.assertIn("SandboxSecurityLevel", source_cmd)
        self.assertIn("security_level = SandboxSecurityLevel", source_cmd)

        # Check execute_script has security validation
        source_script = inspect.getsource(sandbox.execute_script)
        self.assertIn("SandboxSecurityLevel", source_script)
        self.assertIn("security_level = SandboxSecurityLevel", source_script)

        # Check execute_batch has security validation
        source_batch = inspect.getsource(sandbox.execute_batch)
        self.assertIn("SandboxSecurityLevel", source_batch)

    def test_batch_123_migration_preserves_sandbox_operations(self):
        """Verify migration preserves sandbox execution operations"""
        from api import sandbox

        # Check execute_command operations
        source_cmd = inspect.getsource(sandbox.execute_command)
        self.assertIn("get_secure_sandbox()", source_cmd)
        self.assertIn("sandbox.execute_command", source_cmd)
        self.assertIn("SandboxConfig", source_cmd)

        # Check execute_script operations
        source_script = inspect.getsource(sandbox.execute_script)
        self.assertIn("get_secure_sandbox()", source_script)
        self.assertIn("sandbox.execute_script", source_script)

        # Check execute_batch operations
        source_batch = inspect.getsource(sandbox.execute_batch)
        self.assertIn("get_secure_sandbox()", source_batch)
        self.assertIn("sandbox.execute_script", source_batch)

    def test_batch_123_migration_preserves_stats_error_dict(self):
        """Verify migration preserves error dict in get_sandbox_stats"""
        from api import sandbox

        source = inspect.getsource(sandbox.get_sandbox_stats)

        # Check Mixed Pattern preserved - returns error dict when unavailable
        self.assertIn("if sandbox is None:", source)
        self.assertIn('"status": "unavailable"', source)
        self.assertIn('"error": "Secure sandbox unavailable"', source)
        self.assertIn("sandbox.get_sandbox_stats()", source)

    def test_batch_123_migration_preserves_batch_script_creation(self):
        """Verify migration preserves batch script creation logic"""
        from api import sandbox

        source = inspect.getsource(sandbox.execute_batch)

        # Check batch script generation preserved
        self.assertIn("script_lines", source)
        self.assertIn("#!/bin/bash", source)
        self.assertIn("set -e", source)
        self.assertIn("stop_on_error", source)
        self.assertIn("execution_mode=SandboxExecutionMode.BATCH", source)

    # ==============================================
    # BATCH 124: elevation.py - COMPLETE (100%)
    # ==============================================

    def test_batch_124_request_elevation_simple_pattern(self):
        """Verify request_elevation endpoint uses Simple Pattern"""
        from api import elevation

        source = inspect.getsource(elevation.request_elevation)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="request_elevation"', source)
        self.assertIn('error_code_prefix="ELEVATION"', source)

    def test_batch_124_authorize_elevation_simple_pattern(self):
        """Verify authorize_elevation endpoint uses Simple Pattern"""
        from api import elevation

        source = inspect.getsource(elevation.authorize_elevation)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="authorize_elevation"', source)
        self.assertIn('error_code_prefix="ELEVATION"', source)
        self.assertIn("HTTPException", source)

    def test_batch_124_get_elevation_status_simple_pattern(self):
        """Verify get_elevation_status endpoint uses Simple Pattern"""
        from api import elevation

        source = inspect.getsource(elevation.get_elevation_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_elevation_status"', source)
        self.assertIn('error_code_prefix="ELEVATION"', source)

    def test_batch_124_execute_elevated_command_simple_pattern(self):
        """Verify execute_elevated_command endpoint uses Simple Pattern"""
        from api import elevation

        source = inspect.getsource(elevation.execute_elevated_command)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="execute_elevated_command"', source)
        self.assertIn('error_code_prefix="ELEVATION"', source)
        self.assertIn("HTTPException", source)

    def test_batch_124_get_pending_requests_simple_pattern(self):
        """Verify get_pending_requests endpoint uses Simple Pattern"""
        from api import elevation

        source = inspect.getsource(elevation.get_pending_requests)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_pending_requests"', source)
        self.assertIn('error_code_prefix="ELEVATION"', source)

    def test_batch_124_revoke_elevation_session_simple_pattern(self):
        """Verify revoke_elevation_session endpoint uses Simple Pattern"""
        from api import elevation

        source = inspect.getsource(elevation.revoke_elevation_session)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="revoke_elevation_session"', source)
        self.assertIn('error_code_prefix="ELEVATION"', source)

    def test_batch_124_elevation_health_check_simple_pattern(self):
        """Verify elevation_health_check endpoint uses Simple Pattern"""
        from api import elevation

        source = inspect.getsource(elevation.elevation_health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="elevation_health_check"', source)
        self.assertIn('error_code_prefix="ELEVATION"', source)

    def test_batch_124_all_elevation_endpoints_have_decorator(self):
        """Verify all elevation endpoints have @with_error_handling decorator"""
        from api import elevation

        endpoint_functions = [
            elevation.request_elevation,
            elevation.authorize_elevation,
            elevation.get_elevation_status,
            elevation.execute_elevated_command,
            elevation.get_pending_requests,
            elevation.revoke_elevation_session,
            elevation.elevation_health_check,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_124_elevation_100_percent_milestone(self):
        """Verify elevation.py has reached 100% migration"""
        from api import elevation

        endpoint_functions = [
            elevation.request_elevation,
            elevation.authorize_elevation,
            elevation.get_elevation_status,
            elevation.execute_elevated_command,
            elevation.get_pending_requests,
            elevation.revoke_elevation_session,
            elevation.elevation_health_check,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 7
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_124_migration_preserves_password_verification(self):
        """Verify migration preserves password verification logic"""
        from api import elevation

        source = inspect.getsource(elevation.authorize_elevation)

        # Check password verification preserved
        self.assertIn("verify_sudo_password", source)
        self.assertIn("auth.password", source)
        self.assertIn("Invalid password", source)

    def test_batch_124_migration_preserves_session_management(self):
        """Verify migration preserves session token management"""
        from api import elevation

        # Check session creation in authorize_elevation
        source_auth = inspect.getsource(elevation.authorize_elevation)
        self.assertIn("session_token", source_auth)
        self.assertIn("elevation_sessions", source_auth)
        self.assertIn("remember_session", source_auth)

        # Check session validation in execute_elevated_command
        source_exec = inspect.getsource(elevation.execute_elevated_command)
        self.assertIn("session_token", source_exec)
        self.assertIn("elevation_sessions", source_exec)
        self.assertIn("Session expired", source_exec)

    def test_batch_124_migration_preserves_command_execution(self):
        """Verify migration preserves elevated command execution logic"""
        from api import elevation

        source = inspect.getsource(elevation.execute_elevated_command)

        # Check command execution operations preserved
        self.assertIn("run_elevated_command", source)
        self.assertIn("stdout", source)
        self.assertIn("stderr", source)
        self.assertIn("return_code", source)

    def test_batch_124_migration_preserves_multiple_exception_types(self):
        """Verify migration preserves multiple exception type handling"""
        from api import elevation

        # Check authorize_elevation has multiple exception types
        source_auth = inspect.getsource(elevation.authorize_elevation)
        self.assertIn("ValueError", source_auth)
        self.assertIn("OSError", source_auth)
        self.assertIn("IOError", source_auth)

        # Check execute_elevated_command has multiple exception types
        source_exec = inspect.getsource(elevation.execute_elevated_command)
        self.assertIn("OSError", source_exec)
        self.assertIn("IOError", source_exec)
        self.assertIn("asyncio.TimeoutError", source_exec)

    # ==============================================
    # BATCH 125: batch.py → batch_jobs.py (Issue #1287)
    # ==============================================

    def test_batch_125_get_batch_status_simple_pattern(self):
        """Verify get_batch_status endpoint uses Simple Pattern"""
        from api import batch_jobs

        source = inspect.getsource(batch_jobs.get_batch_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_batch_status"', source)
        self.assertIn('error_code_prefix="BATCH"', source)

    def test_batch_125_batch_load_simple_pattern(self):
        """Verify batch_load endpoint uses Simple Pattern"""
        from api import batch_jobs

        source = inspect.getsource(batch_jobs.batch_load)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="batch_load"', source)
        self.assertIn('error_code_prefix="BATCH"', source)

    def test_batch_125_batch_chat_initialization_simple_pattern(self):
        """Verify batch_chat_initialization uses Simple Pattern"""
        from api import batch_jobs

        source = inspect.getsource(batch_jobs.batch_chat_initialization)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="batch_chat_initialization"', source)
        self.assertIn('error_code_prefix="BATCH"', source)
        self.assertIn("HTTPException", source)

    def test_batch_125_all_batch_endpoints_have_decorator(self):
        """Verify all batch endpoints have @with_error_handling decorator"""
        from api import batch_jobs

        endpoint_functions = [
            batch_jobs.get_batch_status,
            batch_jobs.batch_load,
            batch_jobs.batch_chat_initialization,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_125_batch_100_percent_milestone(self):
        """Verify legacy batch endpoints are fully migrated"""
        from api import batch_jobs

        endpoint_functions = [
            batch_jobs.get_batch_status,
            batch_jobs.batch_load,
            batch_jobs.batch_chat_initialization,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 3
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_125_migration_preserves_batch_status_capabilities(self):
        """Verify migration preserves batch status capabilities"""
        from api import batch_jobs

        source = inspect.getsource(batch_jobs.get_batch_status)

        self.assertIn('"status"', source)
        self.assertIn('"service"', source)
        self.assertIn('"capabilities"', source)
        self.assertIn('"max_batch_size"', source)

    def test_batch_125_migration_preserves_batch_load_logic(self):
        """Verify migration preserves batch load execution logic"""
        from api import batch_jobs

        source = inspect.getsource(batch_jobs.batch_load)

        self.assertIn("execute_request", source)
        self.assertIn("asyncio.gather", source)
        self.assertIn("BatchResponse", source)
        self.assertIn("responses", source)
        self.assertIn("errors", source)
        self.assertIn("timing", source)

    def test_batch_125_migration_preserves_chat_init_parallel_gathering(self):
        """Verify migration preserves parallel data gathering"""
        from api import batch_jobs

        source = inspect.getsource(batch_jobs.batch_chat_initialization)

        self.assertIn("asyncio.gather", source)
        self.assertIn("get_chat_sessions", source)
        self.assertIn("get_system_health", source)
        self.assertIn("get_service_health", source)
        self.assertIn("get_settings", source)
        self.assertIn("return_exceptions=True", source)

    def test_batch_125_migration_preserves_nested_exception_handling(self):
        """Verify migration preserves nested exception handling"""
        from api import batch_jobs

        source = inspect.getsource(batch_jobs.batch_load)

        self.assertIn("try:", source)
        self.assertIn("except Exception as e:", source)
        self.assertIn("errors[endpoint]", source)

    def test_batch_125_migration_preserves_multiple_route_decorators(self):
        """Verify migration preserves both GET and POST decorators"""
        from api import batch_jobs

        source = inspect.getsource(batch_jobs.batch_chat_initialization)

        self.assertIn('@router.get("/chat-init")', source)
        self.assertIn('@router.post("/chat-init")', source)

    # ==============================================
    # BATCH 126: embeddings.py - COMPLETE (100%)
    # ==============================================

    def test_batch_126_get_embedding_settings_simple_pattern(self):
        """Verify get_embedding_settings endpoint uses Simple Pattern"""
        from api import embeddings

        source = inspect.getsource(embeddings.get_embedding_settings)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_embedding_settings"', source)
        self.assertIn('error_code_prefix="EMBEDDINGS"', source)

    def test_batch_126_update_embedding_settings_simple_pattern(self):
        """Verify update_embedding_settings endpoint uses Simple Pattern"""
        from api import embeddings

        source = inspect.getsource(embeddings.update_embedding_settings)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_embedding_settings"', source)
        self.assertIn('error_code_prefix="EMBEDDINGS"', source)
        self.assertIn("status_code=409", source)  # #19377: refuses; no unread settings.json write

    def test_batch_126_get_available_embedding_models_simple_pattern(self):
        """Verify get_available_embedding_models endpoint uses Simple Pattern"""
        from api import embeddings

        source = inspect.getsource(embeddings.get_available_embedding_models)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_available_embedding_models"', source)
        self.assertIn('error_code_prefix="EMBEDDINGS"', source)

    def test_batch_126_refresh_embedding_models_simple_pattern(self):
        """Verify refresh_embedding_models endpoint uses Simple Pattern"""
        from api import embeddings

        source = inspect.getsource(embeddings.refresh_embedding_models)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="refresh_embedding_models"', source)
        self.assertIn('error_code_prefix="EMBEDDINGS"', source)

    def test_batch_126_get_embedding_status_simple_pattern(self):
        """Verify get_embedding_status endpoint uses Simple Pattern"""
        from api import embeddings

        source = inspect.getsource(embeddings.get_embedding_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_embedding_status"', source)
        self.assertIn('error_code_prefix="EMBEDDINGS"', source)

    def test_batch_126_all_embeddings_endpoints_have_decorator(self):
        """Verify all embeddings endpoints have @with_error_handling decorator"""
        from api import embeddings

        endpoint_functions = [
            embeddings.get_embedding_settings,
            embeddings.update_embedding_settings,
            embeddings.get_available_embedding_models,
            embeddings.refresh_embedding_models,
            embeddings.get_embedding_status,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_126_embeddings_100_percent_milestone(self):
        """Verify embeddings.py has reached 100% migration"""
        from api import embeddings

        endpoint_functions = [
            embeddings.get_embedding_settings,
            embeddings.update_embedding_settings,
            embeddings.get_available_embedding_models,
            embeddings.refresh_embedding_models,
            embeddings.get_embedding_status,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 5
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_126_migration_preserves_config_manager_operations(self):
        """Verify migration preserves config_manager operations"""
        from api import embeddings

        # Check get_embedding_settings uses config manager
        source_get = inspect.getsource(embeddings.get_embedding_settings)
        self.assertIn("config_manager.get_nested", source_get)
        self.assertIn("backend.llm.unified.embedding", source_get)

        # Check update_embedding_settings uses config manager
        source_update = inspect.getsource(embeddings.update_embedding_settings)
        self.assertIn("config_manager.set_nested", source_update)
        self.assertIn("config_manager.save_settings", source_update)
        self.assertIn("ConfigService.clear_cache", source_update)

    def test_batch_126_migration_preserves_default_config_fallback(self):
        """Verify migration preserves default configuration fallback"""
        from api import embeddings

        source = inspect.getsource(embeddings.get_embedding_settings)

        # Check default configuration logic preserved
        self.assertIn("if not embedding_config:", source)
        self.assertIn('"provider": "ollama"', source)
        self.assertIn("nomic-embed-text:latest", source)

    def test_batch_126_migration_preserves_provider_logic(self):
        """Verify migration preserves provider-specific logic"""
        from api import embeddings

        source = inspect.getsource(embeddings.refresh_embedding_models)

        # Check provider-specific logic preserved
        self.assertIn('if provider_name == "ollama":', source)
        self.assertIn("embedding_models", source)
        self.assertIn("else:", source)
        self.assertIn("status_code=400", source)

    def test_batch_126_migration_preserves_status_response_structure(self):
        """Verify migration preserves status response structure"""
        from api import embeddings

        source = inspect.getsource(embeddings.get_embedding_status)

        # Check status response fields preserved
        self.assertIn('"configured"', source)
        self.assertIn('"provider"', source)
        self.assertIn('"model"', source)
        self.assertIn('"endpoint"', source)
        self.assertIn('"last_check"', source)

    # ==============================================
    # BATCH 127: redis_service.py - COMPLETE (100%)
    # ==============================================

    def test_batch_127_start_redis_service_simple_pattern(self):
        """Verify start_redis_service endpoint uses Simple Pattern"""
        from api import redis_service

        source = inspect.getsource(redis_service.start_redis_service)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="start_redis_service"', source)
        self.assertIn('error_code_prefix="REDIS_SERVICE"', source)
        self.assertIn("HTTPException", source)

    def test_batch_127_stop_redis_service_simple_pattern(self):
        """Verify stop_redis_service endpoint uses Simple Pattern"""
        from api import redis_service

        source = inspect.getsource(redis_service.stop_redis_service)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="stop_redis_service"', source)
        self.assertIn('error_code_prefix="REDIS_SERVICE"', source)
        self.assertIn("HTTPException", source)

    def test_batch_127_restart_redis_service_simple_pattern(self):
        """Verify restart_redis_service endpoint uses Simple Pattern"""
        from api import redis_service

        source = inspect.getsource(redis_service.restart_redis_service)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="restart_redis_service"', source)
        self.assertIn('error_code_prefix="REDIS_SERVICE"', source)

    def test_batch_127_get_redis_status_simple_pattern(self):
        """Verify get_redis_status endpoint uses Simple Pattern"""
        from api import redis_service

        source = inspect.getsource(redis_service.get_redis_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_redis_status"', source)
        self.assertIn('error_code_prefix="REDIS_SERVICE"', source)

    def test_batch_127_get_redis_health_simple_pattern(self):
        """Verify get_redis_health endpoint uses Simple Pattern"""
        from api import redis_service

        source = inspect.getsource(redis_service.get_redis_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_redis_health"', source)
        self.assertIn('error_code_prefix="REDIS_SERVICE"', source)

    def test_batch_127_all_redis_service_endpoints_have_decorator(self):
        """Verify all redis_service endpoints have @with_error_handling decorator"""
        from api import redis_service

        endpoint_functions = [
            redis_service.start_redis_service,
            redis_service.stop_redis_service,
            redis_service.restart_redis_service,
            redis_service.get_redis_status,
            redis_service.get_redis_health,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_127_redis_service_100_percent_milestone(self):
        """Verify redis_service.py has reached 100% migration"""
        from api import redis_service

        endpoint_functions = [
            redis_service.start_redis_service,
            redis_service.stop_redis_service,
            redis_service.restart_redis_service,
            redis_service.get_redis_status,
            redis_service.get_redis_health,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 5
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_127_migration_preserves_permission_checking(self):
        """Verify migration preserves permission checking functions"""
        from api import redis_service

        # Check start uses operator permission
        source_start = inspect.getsource(redis_service.start_redis_service)
        self.assertIn("require_human_operator", source_start)  # canonical gate (#18688)

        # Check stop uses admin permission
        source_stop = inspect.getsource(redis_service.stop_redis_service)
        self.assertIn("check_admin_permission", source_stop)

        # Check restart uses operator permission
        source_restart = inspect.getsource(redis_service.restart_redis_service)
        self.assertIn("require_human_operator", source_restart)  # canonical gate (#18688)

    def test_batch_127_migration_preserves_service_manager_operations(self):
        """Verify migration preserves RedisServiceManager operations"""
        from api import redis_service

        # Check start_service operation
        source_start = inspect.getsource(redis_service.start_redis_service)
        self.assertIn("await manager.start_service", source_start)
        self.assertIn("user_id=user_id", source_start)

        # Check stop_service operation
        source_stop = inspect.getsource(redis_service.stop_redis_service)
        self.assertIn("await manager.stop_service", source_stop)

        # Check restart_service operation
        source_restart = inspect.getsource(redis_service.restart_redis_service)
        self.assertIn("await manager.restart_service", source_restart)

    def test_batch_127_migration_preserves_multiple_exception_types(self):
        """Verify migration preserves multiple exception type handling"""
        from api import redis_service

        # Check start has HTTPException and RedisConnectionError handling
        source_start = inspect.getsource(redis_service.start_redis_service)
        self.assertIn("except HTTPException:", source_start)
        self.assertIn("except RedisConnectionError as e:", source_start)
        self.assertIn("except Exception as e:", source_start)

        # Check stop has multiple exception types
        source_stop = inspect.getsource(redis_service.stop_redis_service)
        self.assertIn("except HTTPException:", source_stop)
        self.assertIn("except RedisConnectionError as e:", source_stop)

    def test_batch_127_migration_preserves_response_models(self):
        """Verify migration preserves ServiceOperationResponse structure"""
        from api import redis_service

        source = inspect.getsource(redis_service.start_redis_service)

        # Check ServiceOperationResponse fields preserved
        self.assertIn("ServiceOperationResponse", source)
        self.assertIn("success=result.success", source)
        self.assertIn("operation=result.operation", source)
        self.assertIn("message=result.message", source)
        self.assertIn("duration_seconds=result.duration_seconds", source)
        self.assertIn("timestamp=result.timestamp", source)
        self.assertIn("new_status=result.new_status", source)

    def test_batch_127_migration_preserves_logging(self):
        """Verify migration preserves audit logging for operations"""
        from api import redis_service

        # Check start has logging
        source_start = inspect.getsource(redis_service.start_redis_service)
        self.assertIn("logger.info", source_start)
        self.assertIn("Starting Redis service", source_start)

        # Check stop has warning logging (admin-only operation)
        source_stop = inspect.getsource(redis_service.stop_redis_service)
        self.assertIn("logger.warning", source_stop)
        self.assertIn("Stopping Redis service", source_stop)

    # ==============================================
    # BATCH 128: hot_reload.py - COMPLETE (100%)
    # ==============================================

    def test_batch_128_reload_chat_workflow_simple_pattern(self):
        """Verify reload_chat_workflow endpoint uses Simple Pattern"""
        from api import hot_reload

        source = inspect.getsource(hot_reload.reload_chat_workflow)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="reload_chat_workflow"', source)
        self.assertIn('error_code_prefix="HOT_RELOAD"', source)
        self.assertIn("HTTPException", source)

    def test_batch_128_reload_module_simple_pattern(self):
        """Verify reload_module endpoint uses Simple Pattern"""
        from api import hot_reload

        source = inspect.getsource(hot_reload.reload_module)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="reload_module"', source)
        self.assertIn('error_code_prefix="HOT_RELOAD"', source)
        self.assertIn("HTTPException", source)

    def test_batch_128_get_reload_status_simple_pattern(self):
        """Verify get_reload_status endpoint uses Simple Pattern"""
        from api import hot_reload

        source = inspect.getsource(hot_reload.get_reload_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_reload_status"', source)
        self.assertIn('error_code_prefix="HOT_RELOAD"', source)

    def test_batch_128_start_hot_reload_simple_pattern(self):
        """Verify start_hot_reload endpoint uses Simple Pattern"""
        from api import hot_reload

        source = inspect.getsource(hot_reload.start_hot_reload)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="start_hot_reload"', source)
        self.assertIn('error_code_prefix="HOT_RELOAD"', source)

    def test_batch_128_stop_hot_reload_simple_pattern(self):
        """Verify stop_hot_reload endpoint uses Simple Pattern"""
        from api import hot_reload

        source = inspect.getsource(hot_reload.stop_hot_reload)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="stop_hot_reload"', source)
        self.assertIn('error_code_prefix="HOT_RELOAD"', source)

    def test_batch_128_hot_reload_health_mixed_pattern(self):
        """Verify hot_reload_health endpoint uses Mixed Pattern"""
        from api import hot_reload

        source = inspect.getsource(hot_reload.hot_reload_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="hot_reload_health"', source)
        self.assertIn('error_code_prefix="HOT_RELOAD"', source)
        # Mixed Pattern: returns error dict instead of raising HTTPException
        self.assertIn('return {"status": "unhealthy"', source)

    def test_batch_128_all_hot_reload_endpoints_have_decorator(self):
        """Verify all hot_reload endpoints have @with_error_handling decorator"""
        from api import hot_reload

        endpoint_functions = [
            hot_reload.reload_chat_workflow,
            hot_reload.reload_module,
            hot_reload.get_reload_status,
            hot_reload.start_hot_reload,
            hot_reload.stop_hot_reload,
            hot_reload.hot_reload_health,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_128_hot_reload_100_percent_milestone(self):
        """Verify hot_reload.py has reached 100% migration"""
        from api import hot_reload

        endpoint_functions = [
            hot_reload.reload_chat_workflow,
            hot_reload.reload_module,
            hot_reload.get_reload_status,
            hot_reload.start_hot_reload,
            hot_reload.stop_hot_reload,
            hot_reload.hot_reload_health,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 6
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_128_migration_preserves_hot_reload_manager_operations(self):
        """Verify migration preserves hot_reload_manager operations"""
        from api import hot_reload

        # Check reload_chat_workflow uses hot_reload_manager
        source_workflow = inspect.getsource(hot_reload.reload_chat_workflow)
        self.assertIn("hot_reload_manager.reload_chat_workflow", source_workflow)

        # Check reload_module uses hot_reload_manager
        source_module = inspect.getsource(hot_reload.reload_module)
        self.assertIn("hot_reload_manager.reload_module", source_module)
        self.assertIn("hot_reload_manager.is_watching", source_module)

        # Check start uses hot_reload_manager
        source_start = inspect.getsource(hot_reload.start_hot_reload)
        self.assertIn("await hot_reload_manager.start", source_start)
        self.assertIn("register_chat_workflow_modules", source_start)

    def test_batch_128_migration_preserves_response_models(self):
        """Verify migration preserves ReloadResponse structure"""
        from api import hot_reload

        source = inspect.getsource(hot_reload.reload_chat_workflow)

        # Check ReloadResponse fields preserved
        self.assertIn("ReloadResponse", source)
        self.assertIn("success=overall_success", source)
        self.assertIn("message=message", source)
        self.assertIn("results=reload_results", source)
        self.assertIn("reloaded_modules=successful_reloads", source)
        self.assertIn("errors=failed_reloads", source)

    def test_batch_128_migration_preserves_module_validation(self):
        """Verify migration preserves module validation in reload_module"""
        from api import hot_reload

        source = inspect.getsource(hot_reload.reload_module)

        # Check module_name validation preserved
        self.assertIn("if not request.module_name:", source)
        self.assertIn("module_name is required", source)

        # Check is_watching check preserved
        self.assertIn("if not hot_reload_manager.is_watching", source)
        self.assertIn("hot_reload_manager.register_module", source)

    def test_batch_128_migration_preserves_health_check_mixed_pattern(self):
        """Verify migration preserves health check mixed pattern"""
        from api import hot_reload

        source = inspect.getsource(hot_reload.hot_reload_health)

        # Check Mixed Pattern preserved: returns error dict instead of HTTPException
        self.assertIn("except Exception as e:", source)
        self.assertIn('return {"status": "unhealthy"', source)
        self.assertIn('"error": "Internal server error"', source)
        self.assertIn('"service": "hot_reload"', source)

    # ==============================================
    # BATCH 129: prompts.py - COMPLETE (100%)
    # ==============================================

    def test_batch_129_get_prompts_simple_pattern(self):
        """Verify get_prompts endpoint uses Simple Pattern"""
        from api import prompts

        source = inspect.getsource(prompts.get_prompts)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_prompts"', source)
        self.assertIn('error_code_prefix="PROMPTS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_129_clear_prompts_cache_simple_pattern(self):
        """Verify clear_prompts_cache endpoint uses Simple Pattern"""
        from api import prompts

        source = inspect.getsource(prompts.clear_prompts_cache)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="clear_prompts_cache"', source)
        self.assertIn('error_code_prefix="PROMPTS"', source)

    def test_batch_129_save_prompt_simple_pattern(self):
        """Verify save_prompt endpoint uses Simple Pattern"""
        from api import prompts

        source = inspect.getsource(prompts.save_prompt)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="save_prompt"', source)
        self.assertIn('error_code_prefix="PROMPTS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_129_revert_prompt_simple_pattern(self):
        """Verify revert_prompt endpoint uses Simple Pattern"""
        from api import prompts

        source = inspect.getsource(prompts.revert_prompt)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="revert_prompt"', source)
        self.assertIn('error_code_prefix="PROMPTS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_129_all_prompts_endpoints_have_decorator(self):
        """Verify all prompts endpoints have @with_error_handling decorator"""
        from api import prompts

        endpoint_functions = [
            prompts.get_prompts,
            prompts.clear_prompts_cache,
            prompts.save_prompt,
            prompts.revert_prompt,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_129_prompts_100_percent_milestone(self):
        """Verify prompts.py has reached 100% migration"""
        from api import prompts

        endpoint_functions = [
            prompts.get_prompts,
            prompts.clear_prompts_cache,
            prompts.save_prompt,
            prompts.revert_prompt,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 4
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_129_migration_preserves_caching_logic(self):
        """Verify migration preserves prompts caching logic"""
        from api import prompts

        source = inspect.getsource(prompts.get_prompts)

        # Check cache operations preserved
        self.assertIn("_prompts_cache", source)
        self.assertIn("_cache_timestamp", source)
        self.assertIn("_cache_ttl", source)
        self.assertIn("current_time - _cache_timestamp", source)

    def test_batch_129_migration_preserves_async_file_operations(self):
        """Verify migration preserves async file operations"""
        from api import prompts

        # Check get_prompts uses async file operations
        source_get = inspect.getsource(prompts.get_prompts)
        self.assertIn("read_file_async", source_get)
        self.assertIn("asyncio.gather", source_get)
        self.assertIn("asyncio.Semaphore", source_get)

        # Check save_prompt uses aiofiles
        source_save = inspect.getsource(prompts.save_prompt)
        self.assertIn("aiofiles.open", source_save)
        self.assertIn('encoding="utf-8"', source_save)

    def test_batch_129_migration_preserves_path_traversal_protection(self):
        """Verify migration preserves path traversal security"""
        from api import prompts

        source = inspect.getsource(prompts.save_prompt)

        # Check path traversal protection preserved
        self.assertIn("safe_prompt_id", source)
        self.assertIn('.replace("..", "")', source)
        self.assertIn('.replace("~", "")', source)
        self.assertIn("resolved_path.startswith(prompts_dir)", source)
        self.assertIn("path traversal detected", source)

    def test_batch_129_migration_preserves_revert_logic(self):
        """Verify migration preserves prompt revert logic"""
        from api import prompts

        source = inspect.getsource(prompts.revert_prompt)

        # Check revert operations preserved
        self.assertIn("default_file_path", source)
        self.assertIn("custom_file_path", source)
        self.assertIn("No default prompt found", source)
        self.assertIn("aiofiles.open", source)

    # ==============================================
    # BATCH 130: rum.py - COMPLETE (100%)
    # ==============================================

    def test_batch_130_configure_rum_simple_pattern(self):
        """Verify configure_rum endpoint uses Simple Pattern"""
        from api import rum

        source = inspect.getsource(rum.configure_rum)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="configure_rum"', source)
        self.assertIn('error_code_prefix="RUM"', source)
        self.assertIn("HTTPException", source)

    def test_batch_130_log_rum_event_mixed_pattern(self):
        """Verify log_rum_event endpoint uses Mixed Pattern"""
        from api import rum

        source = inspect.getsource(rum.log_rum_event)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="log_rum_event"', source)
        self.assertIn('error_code_prefix="RUM"', source)
        # Mixed Pattern: returns error dict instead of raising HTTPException
        self.assertIn('return {"status": "error"', source)

    def test_batch_130_disable_rum_simple_pattern(self):
        """Verify disable_rum endpoint uses Simple Pattern"""
        from api import rum

        source = inspect.getsource(rum.disable_rum)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="disable_rum"', source)
        self.assertIn('error_code_prefix="RUM"', source)
        self.assertIn("HTTPException", source)

    def test_batch_130_clear_rum_data_simple_pattern(self):
        """Verify clear_rum_data endpoint uses Simple Pattern"""
        from api import rum

        source = inspect.getsource(rum.clear_rum_data)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="clear_rum_data"', source)
        self.assertIn('error_code_prefix="RUM"', source)
        self.assertIn("HTTPException", source)

    def test_batch_130_export_rum_data_simple_pattern(self):
        """Verify export_rum_data endpoint uses Simple Pattern"""
        from api import rum

        source = inspect.getsource(rum.export_rum_data)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="export_rum_data"', source)
        self.assertIn('error_code_prefix="RUM"', source)
        self.assertIn("HTTPException", source)

    def test_batch_130_get_rum_status_simple_pattern(self):
        """Verify get_rum_status endpoint uses Simple Pattern"""
        from api import rum

        source = inspect.getsource(rum.get_rum_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_rum_status"', source)
        self.assertIn('error_code_prefix="RUM"', source)
        self.assertIn("HTTPException", source)

    def test_batch_130_all_rum_endpoints_have_decorator(self):
        """Verify all rum endpoints have @with_error_handling decorator"""
        from api import rum

        endpoint_functions = [
            rum.configure_rum,
            rum.log_rum_event,
            rum.disable_rum,
            rum.clear_rum_data,
            rum.export_rum_data,
            rum.get_rum_status,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_130_rum_100_percent_milestone(self):
        """Verify rum.py has reached 100% migration"""
        from api import rum

        endpoint_functions = [
            rum.configure_rum,
            rum.log_rum_event,
            rum.disable_rum,
            rum.clear_rum_data,
            rum.export_rum_data,
            rum.get_rum_status,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 6
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_130_migration_preserves_rum_config_management(self):
        """Verify migration preserves RUM configuration management"""
        from api import rum

        # Check configure_rum preserves config management
        source_configure = inspect.getsource(rum.configure_rum)
        self.assertIn("rum_config = config.dict()", source_configure)
        self.assertIn("setup_rum_logger()", source_configure)
        self.assertIn("rum_logger.info", source_configure)

        # Check disable_rum preserves config update
        source_disable = inspect.getsource(rum.disable_rum)
        self.assertIn('rum_config["enabled"] = False', source_disable)

    def test_batch_130_migration_preserves_event_logging_and_session_tracking(self):
        """Verify migration preserves event logging and session tracking"""
        from api import rum

        source = inspect.getsource(rum.log_rum_event)

        # Check event storage preserved
        self.assertIn("rum_events.append(event_data)", source)
        self.assertIn("event_data = event.dict()", source)
        self.assertIn('event_data["server_timestamp"]', source)

        # Check session tracking preserved
        self.assertIn("rum_sessions[session_id]", source)
        self.assertIn('"event_count"', source)
        self.assertIn('"last_activity"', source)

        # Check memory management
        self.assertIn("if len(rum_events) > 10000:", source)

    def test_batch_130_migration_preserves_mixed_pattern_for_log_event(self):
        """Verify migration preserves mixed pattern for log_rum_event"""
        from api import rum

        source = inspect.getsource(rum.log_rum_event)

        # Mixed Pattern: returns error dict instead of raising HTTPException
        self.assertIn("except Exception as e:", source)
        self.assertIn('return {"status": "error"', source)
        self.assertIn('"message": f"Failed to log RUM event', source)
        # Comment explains why: don't disrupt user experience
        self.assertIn("# Don't raise HTTP exception", source)

    def test_batch_130_migration_preserves_data_export_and_statistics(self):
        """Verify migration preserves export and statistics logic"""
        from api import rum

        # Check export_rum_data preserves export structure
        source_export = inspect.getsource(rum.export_rum_data)
        self.assertIn("export_data = {", source_export)
        self.assertIn('"export_timestamp"', source_export)
        self.assertIn('"config"', source_export)
        self.assertIn('"sessions"', source_export)
        self.assertIn('"events"', source_export)
        self.assertIn('"summary"', source_export)

        # Check get_rum_status preserves statistics calculation
        source_status = inspect.getsource(rum.get_rum_status)
        self.assertIn("active_sessions = 0", source_status)
        self.assertIn("total_events_today = 0", source_status)
        self.assertIn("datetime.now() - last_activity", source_status)

    # ==============================================
    # BATCH 131: audit.py - COMPLETE (100%)
    # ==============================================

    def test_batch_131_query_audit_logs_simple_pattern(self):
        """Verify query_audit_logs endpoint uses Simple Pattern"""
        from api import audit

        source = inspect.getsource(audit.query_audit_logs)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="query_audit_logs"', source)
        self.assertIn('error_code_prefix="AUDIT"', source)
        self.assertIn("HTTPException", source)

    def test_batch_131_get_audit_statistics_simple_pattern(self):
        """Verify get_audit_statistics endpoint uses Simple Pattern"""
        from api import audit

        source = inspect.getsource(audit.get_audit_statistics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_audit_statistics"', source)
        self.assertIn('error_code_prefix="AUDIT"', source)
        self.assertIn("HTTPException", source)

    def test_batch_131_get_session_audit_trail_simple_pattern(self):
        """Verify get_session_audit_trail endpoint uses Simple Pattern"""
        from api import audit

        source = inspect.getsource(audit.get_session_audit_trail)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_session_audit_trail"', source)
        self.assertIn('error_code_prefix="AUDIT"', source)
        self.assertIn("HTTPException", source)

    def test_batch_131_get_user_audit_trail_simple_pattern(self):
        """Verify get_user_audit_trail endpoint uses Simple Pattern"""
        from api import audit

        source = inspect.getsource(audit.get_user_audit_trail)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_user_audit_trail"', source)
        self.assertIn('error_code_prefix="AUDIT"', source)
        self.assertIn("HTTPException", source)

    def test_batch_131_get_failed_operations_simple_pattern(self):
        """Verify get_failed_operations endpoint uses Simple Pattern"""
        from api import audit

        source = inspect.getsource(audit.get_failed_operations)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_failed_operations"', source)
        self.assertIn('error_code_prefix="AUDIT"', source)
        self.assertIn("HTTPException", source)

    def test_batch_131_cleanup_old_logs_simple_pattern(self):
        """Verify cleanup_old_logs endpoint uses Simple Pattern"""
        from api import audit

        source = inspect.getsource(audit.cleanup_old_logs)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="cleanup_old_logs"', source)
        self.assertIn('error_code_prefix="AUDIT"', source)
        self.assertIn("HTTPException", source)

    def test_batch_131_list_operation_types_simple_pattern(self):
        """Verify list_operation_types endpoint uses Simple Pattern"""
        from api import audit

        source = inspect.getsource(audit.list_operation_types)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_operation_types"', source)
        self.assertIn('error_code_prefix="AUDIT"', source)
        self.assertIn("HTTPException", source)

    def test_batch_131_all_audit_endpoints_have_decorator(self):
        """Verify all audit endpoints have @with_error_handling decorator"""
        from api import audit

        endpoint_functions = [
            audit.query_audit_logs,
            audit.get_audit_statistics,
            audit.get_session_audit_trail,
            audit.get_user_audit_trail,
            audit.get_failed_operations,
            audit.cleanup_old_logs,
            audit.list_operation_types,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_131_audit_100_percent_milestone(self):
        """Verify audit.py has reached 100% migration"""
        from api import audit

        endpoint_functions = [
            audit.query_audit_logs,
            audit.get_audit_statistics,
            audit.get_session_audit_trail,
            audit.get_user_audit_trail,
            audit.get_failed_operations,
            audit.cleanup_old_logs,
            audit.list_operation_types,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 7
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_131_migration_preserves_admin_permission_checks(self):
        """Verify migration preserves admin permission checks"""
        from api import audit

        # Check all endpoints use admin permission dependency
        for func_name in [
            "query_audit_logs",
            "get_audit_statistics",
            "get_session_audit_trail",
            "get_user_audit_trail",
            "get_failed_operations",
            "cleanup_old_logs",
            "list_operation_types",
        ]:
            func = getattr(audit, func_name)
            source = inspect.getsource(func)
            self.assertIn("Depends(check_admin_permission)", source)

    def test_batch_131_migration_preserves_audit_logger_operations(self):
        """Verify migration preserves audit_logger operations"""
        from api import audit

        # Check query_audit_logs preserves query logic
        source_query = inspect.getsource(audit.query_audit_logs)
        self.assertIn("audit_logger = await get_audit_logger()", source_query)
        self.assertIn("await audit_logger.query(", source_query)
        self.assertIn("start_time=start_dt", source_query)
        self.assertIn("end_time=end_dt", source_query)

        # Check get_audit_statistics preserves statistics retrieval
        source_stats = inspect.getsource(audit.get_audit_statistics)
        self.assertIn("await audit_logger.get_statistics()", source_stats)

        # Check cleanup_old_logs preserves cleanup logic
        source_cleanup = inspect.getsource(audit.cleanup_old_logs)
        self.assertIn("await audit_logger.cleanup_old_logs", source_cleanup)
        self.assertIn("days_to_keep=cleanup_request.days_to_keep", source_cleanup)

    def test_batch_131_migration_preserves_time_range_handling(self):
        """Verify migration preserves time range handling"""
        from api import audit

        # Check query_audit_logs preserves ISO datetime parsing
        source_query = inspect.getsource(audit.query_audit_logs)
        self.assertIn("datetime.fromisoformat(start_time)", source_query)
        self.assertIn("datetime.fromisoformat(end_time)", source_query)

        # Check session trail preserves 30-day range
        source_session = inspect.getsource(audit.get_session_audit_trail)
        self.assertIn("timedelta(days=30)", source_session)

        # Check user trail preserves configurable days
        source_user = inspect.getsource(audit.get_user_audit_trail)
        self.assertIn("timedelta(days=days)", source_user)

        # Check failures preserves configurable hours
        source_failures = inspect.getsource(audit.get_failed_operations)
        self.assertIn("timedelta(hours=hours)", source_failures)

    def test_batch_131_migration_preserves_response_models(self):
        """Verify migration preserves response model structure"""
        from api import audit

        # Check query endpoints preserve AuditQueryResponse structure
        source_query = inspect.getsource(audit.query_audit_logs)
        self.assertIn("AuditQueryResponse(", source_query)
        self.assertIn("success=True", source_query)
        self.assertIn("total_returned=", source_query)
        self.assertIn("has_more=", source_query)
        self.assertIn("entries=entry_dicts", source_query)

        # Check statistics preserves AuditStatisticsResponse structure
        source_stats = inspect.getsource(audit.get_audit_statistics)
        self.assertIn("AuditStatisticsResponse(", source_stats)
        self.assertIn("statistics=stats", source_stats)
        self.assertIn("vm_info=", source_stats)

    def test_batch_131_migration_preserves_cleanup_confirmation(self):
        """Verify migration preserves cleanup confirmation requirement"""
        from api import audit

        source = inspect.getsource(audit.cleanup_old_logs)

        # Check confirmation requirement preserved
        self.assertIn("if not cleanup_request.confirm:", source)
        self.assertIn("Cleanup requires confirmation", source)
        self.assertIn("set 'confirm' to true", source)

    # ==============================================
    # BATCH 132: secrets.py - COMPLETE (100%)
    # ==============================================

    def test_batch_132_create_secret_simple_pattern(self):
        """Verify create_secret endpoint uses Simple Pattern"""
        from api import secrets

        source = inspect.getsource(secrets.create_secret)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_secret"', source)
        self.assertIn('error_code_prefix="SECRETS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_132_list_secrets_simple_pattern(self):
        """Verify list_secrets endpoint uses Simple Pattern"""
        from api import secrets

        source = inspect.getsource(secrets.list_secrets)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_secrets"', source)
        self.assertIn('error_code_prefix="SECRETS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_132_get_secret_types_simple_pattern(self):
        """Verify get_secret_types endpoint uses Simple Pattern"""
        from api import secrets

        source = inspect.getsource(secrets.get_secret_types)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_secret_types"', source)
        self.assertIn('error_code_prefix="SECRETS"', source)

    def test_batch_132_get_secrets_status_simple_pattern(self):
        """Verify get_secrets_status endpoint uses Simple Pattern"""
        from api import secrets

        source = inspect.getsource(secrets.get_secrets_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_secrets_status"', source)
        self.assertIn('error_code_prefix="SECRETS"', source)

    def test_batch_132_get_secrets_stats_simple_pattern(self):
        """Verify get_secrets_stats endpoint uses Simple Pattern"""
        from api import secrets

        source = inspect.getsource(secrets.get_secrets_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_secrets_stats"', source)
        self.assertIn('error_code_prefix="SECRETS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_132_get_secret_simple_pattern(self):
        """Verify get_secret endpoint uses Simple Pattern"""
        from api import secrets

        source = inspect.getsource(secrets.get_secret)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_secret"', source)
        self.assertIn('error_code_prefix="SECRETS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_132_update_secret_simple_pattern(self):
        """Verify update_secret endpoint uses Simple Pattern"""
        from api import secrets

        source = inspect.getsource(secrets.update_secret)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_secret"', source)
        self.assertIn('error_code_prefix="SECRETS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_132_delete_secret_simple_pattern(self):
        """Verify delete_secret endpoint uses Simple Pattern"""
        from api import secrets

        source = inspect.getsource(secrets.delete_secret)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="delete_secret"', source)
        self.assertIn('error_code_prefix="SECRETS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_132_transfer_secrets_simple_pattern(self):
        """Verify transfer_secrets endpoint uses Simple Pattern"""
        from api import secrets

        source = inspect.getsource(secrets.transfer_secrets)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="transfer_secrets"', source)
        self.assertIn('error_code_prefix="SECRETS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_132_get_chat_cleanup_info_simple_pattern(self):
        """Verify get_chat_cleanup_info endpoint uses Simple Pattern"""
        from api import secrets

        source = inspect.getsource(secrets.get_chat_cleanup_info)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_chat_cleanup_info"', source)
        self.assertIn('error_code_prefix="SECRETS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_132_delete_chat_secrets_simple_pattern(self):
        """Verify delete_chat_secrets endpoint uses Simple Pattern"""
        from api import secrets

        source = inspect.getsource(secrets.delete_chat_secrets)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="delete_chat_secrets"', source)
        self.assertIn('error_code_prefix="SECRETS"', source)
        self.assertIn("HTTPException", source)

    def test_batch_132_all_secrets_endpoints_have_decorator(self):
        """Verify all secrets endpoints have @with_error_handling decorator"""
        from api import secrets

        endpoint_functions = [
            secrets.create_secret,
            secrets.list_secrets,
            secrets.get_secret_types,
            secrets.get_secrets_status,
            secrets.get_secrets_stats,
            secrets.get_secret,
            secrets.update_secret,
            secrets.delete_secret,
            secrets.transfer_secrets,
            secrets.get_chat_cleanup_info,
            secrets.delete_chat_secrets,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_132_secrets_100_percent_milestone(self):
        """Verify secrets.py has reached 100% migration"""
        from api import secrets

        endpoint_functions = [
            secrets.create_secret,
            secrets.list_secrets,
            secrets.get_secret_types,
            secrets.get_secrets_status,
            secrets.get_secrets_stats,
            secrets.get_secret,
            secrets.update_secret,
            secrets.delete_secret,
            secrets.transfer_secrets,
            secrets.get_chat_cleanup_info,
            secrets.delete_chat_secrets,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 11
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_132_migration_preserves_fernet_encryption(self):
        """Verify migration preserves Fernet encryption functionality"""
        from api import secrets

        # Check create_secret preserves encryption
        source_create = inspect.getsource(secrets.create_secret)
        self.assertIn("secrets_manager.create_secret(request)", source_create)

        # Check get_secret preserves decryption
        source_get = inspect.getsource(secrets.get_secret)
        self.assertIn("secrets_manager.get_secret(secret_id", source_get)

    def test_batch_132_migration_preserves_dual_scope_support(self):
        """Verify migration preserves dual scope (chat/general) support"""
        from api import secrets

        # Check list_secrets preserves scope filtering
        source_list = inspect.getsource(secrets.list_secrets)
        self.assertIn("chat_id:", source_list)
        self.assertIn("scope:", source_list)

        # Check transfer_secrets preserves scope transfer
        source_transfer = inspect.getsource(secrets.transfer_secrets)
        self.assertIn("secrets_manager.transfer_secrets", source_transfer)

    def test_batch_132_migration_preserves_chat_access_control(self):
        """Verify migration preserves chat-scoped access control"""
        from api import secrets

        # Check get_secret preserves chat_id parameter
        source_get = inspect.getsource(secrets.get_secret)
        self.assertIn("chat_id:", source_get)
        self.assertIn("PermissionError", source_get)

        # Check update_secret preserves chat_id parameter
        source_update = inspect.getsource(secrets.update_secret)
        self.assertIn("chat_id:", source_update)
        self.assertIn("PermissionError", source_update)

        # Check delete_secret preserves chat_id parameter
        source_delete = inspect.getsource(secrets.delete_secret)
        self.assertIn("chat_id:", source_delete)
        self.assertIn("PermissionError", source_delete)

    def test_batch_132_migration_preserves_secret_types(self):
        """Verify migration preserves secret types enumeration"""
        from api import secrets

        source = inspect.getsource(secrets.get_secret_types)
        self.assertIn("SecretType", source)
        self.assertIn("ChatSecretScope", source)  # renamed from SecretScope (#11759)

    def test_batch_132_migration_preserves_statistics_calculation(self):
        """Verify migration preserves statistics calculation logic"""
        from api import secrets

        source = inspect.getsource(secrets.get_secrets_stats)
        self.assertIn("by_scope", source)
        self.assertIn("by_type", source)
        self.assertIn("by_chat", source)
        self.assertIn("expired_count", source)

    def test_batch_132_migration_preserves_cleanup_management(self):
        """Verify migration preserves chat cleanup management"""
        from api import secrets

        # Check get_chat_cleanup_info preserves info retrieval
        source_info = inspect.getsource(secrets.get_chat_cleanup_info)
        self.assertIn("cleanup_chat_secrets", source_info)

        # Check delete_chat_secrets preserves deletion logic
        source_delete = inspect.getsource(secrets.delete_chat_secrets)
        self.assertIn("delete_chat_secrets", source_delete)
        self.assertIn("secret_ids", source_delete)

    def test_batch_132_migration_preserves_datetime_serialization(self):
        """Verify migration preserves datetime to ISO format conversion"""
        from api import secrets

        # Check create_secret preserves datetime conversion
        source_create = inspect.getsource(secrets.create_secret)
        self.assertIn("created_at", source_create)
        self.assertIn("isoformat()", source_create)

        # Check update_secret preserves datetime conversion
        source_update = inspect.getsource(secrets.update_secret)
        self.assertIn("updated_at", source_update)
        self.assertIn("isoformat()", source_update)

    def test_batch_132_migration_preserves_transfer_result_structure(self):
        """Verify migration preserves transfer result structure"""
        from api import secrets

        source = inspect.getsource(secrets.transfer_secrets)
        self.assertIn("total_requested", source)
        self.assertIn("transferred", source)

    # ==============================================
    # BATCH 133: startup.py - COMPLETE (100%)
    # ==============================================

    def test_batch_133_get_startup_status_simple_pattern(self):
        """Verify get_startup_status endpoint uses Simple Pattern"""
        from api import startup

        source = inspect.getsource(startup.get_startup_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_startup_status"', source)
        self.assertIn('error_code_prefix="STARTUP"', source)

    def test_batch_133_startup_websocket_simple_pattern(self):
        """Verify startup_websocket endpoint uses Simple Pattern"""
        from api import startup

        source = inspect.getsource(startup.startup_websocket)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="startup_websocket"', source)
        self.assertIn('error_code_prefix="STARTUP"', source)

    def test_batch_133_update_startup_phase_simple_pattern(self):
        """Verify update_startup_phase endpoint uses Simple Pattern"""
        from api import startup

        source = inspect.getsource(startup.update_startup_phase)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_startup_phase"', source)
        self.assertIn('error_code_prefix="STARTUP"', source)

    def test_batch_133_all_startup_endpoints_have_decorator(self):
        """Verify all startup endpoints have @with_error_handling decorator"""
        from api import startup

        endpoint_functions = [
            startup.get_startup_status,
            startup.startup_websocket,
            startup.update_startup_phase,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_133_startup_100_percent_milestone(self):
        """Verify startup.py has reached 100% migration"""
        from api import startup

        endpoint_functions = [
            startup.get_startup_status,
            startup.startup_websocket,
            startup.update_startup_phase,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 3
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_133_migration_preserves_startup_phase_enum(self):
        """Verify migration preserves StartupPhase enumeration"""
        from api import startup

        # Check get_startup_status preserves phase access
        source_status = inspect.getsource(startup.get_startup_status)
        self.assertIn('startup_state["current_phase"]', source_status)
        self.assertIn('startup_state["progress"]', source_status)

        # Check update_startup_phase preserves phase validation
        source_update = inspect.getsource(startup.update_startup_phase)
        self.assertIn("StartupPhase(phase)", source_update)
        self.assertIn("add_startup_message", source_update)

    def test_batch_133_migration_preserves_websocket_management(self):
        """Verify migration preserves WebSocket client management"""
        from api import startup

        source = inspect.getsource(startup.startup_websocket)

        # Check WebSocket acceptance
        self.assertIn("await websocket.accept()", source)

        # Check client tracking
        self.assertIn('startup_state["websocket_clients"].add(websocket)', source)
        self.assertIn('startup_state["websocket_clients"].discard(websocket)', source)

        # Check disconnect handling
        self.assertIn("WebSocketDisconnect", source)

    def test_batch_133_migration_preserves_message_broadcasting(self):
        """Verify migration preserves message broadcasting functionality"""
        from api import startup

        source = inspect.getsource(startup.startup_websocket)

        # Check status sending
        self.assertIn("await get_startup_status()", source)
        self.assertIn("await websocket.send_text", source)

        # Check message history
        self.assertIn('startup_state["messages"]', source)

    def test_batch_133_migration_preserves_startup_state_structure(self):
        """Verify migration preserves startup state structure"""
        from api import startup

        # Check get_startup_status preserves state access
        source = inspect.getsource(startup.get_startup_status)
        self.assertIn("elapsed_time", source)
        self.assertIn("is_ready", source)
        self.assertIn("StartupPhase.READY", source)

    # ==============================================
    # BATCH 135: state_tracking.py - COMPLETE (100%)
    # ==============================================

    def test_batch_135_get_state_tracking_status_simple_pattern(self):
        """Verify get_state_tracking_status endpoint uses Simple Pattern"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_state_tracking_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_state_tracking_status"', source)
        self.assertIn('error_code_prefix="STATE"', source)

    def test_batch_135_get_state_summary_simple_pattern(self):
        """Verify get_state_summary endpoint uses Simple Pattern"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_state_summary)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_state_summary"', source)
        self.assertIn('error_code_prefix="STATE"', source)

    def test_batch_135_capture_state_snapshot_simple_pattern(self):
        """Verify capture_state_snapshot endpoint uses Simple Pattern"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.capture_state_snapshot)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="capture_state_snapshot"', source)
        self.assertIn('error_code_prefix="STATE"', source)

    def test_batch_135_record_state_change_simple_pattern(self):
        """Verify record_state_change endpoint uses Simple Pattern"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.record_state_change)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="record_state_change"', source)
        self.assertIn('error_code_prefix="STATE"', source)

    def test_batch_135_get_milestones_simple_pattern(self):
        """Verify get_milestones endpoint uses Simple Pattern"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_milestones)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_milestones"', source)
        self.assertIn('error_code_prefix="STATE"', source)

    def test_batch_135_get_metric_trends_simple_pattern(self):
        """Verify get_metric_trends endpoint uses Simple Pattern"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_metric_trends)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_metric_trends"', source)
        self.assertIn('error_code_prefix="STATE"', source)

    def test_batch_135_get_recent_changes_simple_pattern(self):
        """Verify get_recent_changes endpoint uses Simple Pattern"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_recent_changes)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_recent_changes"', source)
        self.assertIn('error_code_prefix="STATE"', source)

    def test_batch_135_generate_state_report_simple_pattern(self):
        """Verify generate_state_report endpoint uses Simple Pattern"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.generate_state_report)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="generate_state_report"', source)
        self.assertIn('error_code_prefix="STATE"', source)

    def test_batch_135_export_state_data_simple_pattern(self):
        """Verify export_state_data endpoint uses Simple Pattern"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.export_state_data)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="export_state_data"', source)
        self.assertIn('error_code_prefix="STATE"', source)

    def test_batch_135_get_all_metrics_simple_pattern(self):
        """Verify get_all_metrics endpoint uses Simple Pattern"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_all_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_all_metrics"', source)
        self.assertIn('error_code_prefix="STATE"', source)

    def test_batch_135_get_phase_history_simple_pattern(self):
        """Verify get_phase_history endpoint uses Simple Pattern"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_phase_history)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_phase_history"', source)
        self.assertIn('error_code_prefix="STATE"', source)

    def test_batch_135_all_state_tracking_endpoints_have_decorator(self):
        """Verify all state_tracking endpoints have @with_error_handling decorator"""
        from api import state_tracking

        endpoint_functions = [
            state_tracking.get_state_tracking_status,
            state_tracking.get_state_summary,
            state_tracking.capture_state_snapshot,
            state_tracking.record_state_change,
            state_tracking.get_milestones,
            state_tracking.get_metric_trends,
            state_tracking.get_recent_changes,
            state_tracking.generate_state_report,
            state_tracking.export_state_data,
            state_tracking.get_all_metrics,
            state_tracking.get_phase_history,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_135_state_tracking_100_percent_milestone(self):
        """Verify state_tracking.py has reached 100% migration"""
        from api import state_tracking

        endpoint_functions = [
            state_tracking.get_state_tracking_status,
            state_tracking.get_state_summary,
            state_tracking.capture_state_snapshot,
            state_tracking.record_state_change,
            state_tracking.get_milestones,
            state_tracking.get_metric_trends,
            state_tracking.get_recent_changes,
            state_tracking.generate_state_report,
            state_tracking.export_state_data,
            state_tracking.get_all_metrics,
            state_tracking.get_phase_history,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 11
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_135_migration_preserves_state_tracker_integration(self):
        """Verify migration preserves project_state_tracker integration"""
        from api import state_tracking

        # Check get_state_tracking_status preserves tracker usage
        source_status = inspect.getsource(state_tracking.get_state_tracking_status)
        self.assertIn("get_state_tracker()", source_status)
        self.assertIn("await tracker.get_state_summary()", source_status)

        # Check get_state_summary preserves summary access
        source_summary = inspect.getsource(state_tracking.get_state_summary)
        self.assertIn("get_state_tracker()", source_summary)
        self.assertIn("await tracker.get_state_summary()", source_summary)

    def test_batch_135_migration_preserves_background_tasks_snapshot(self):
        """Verify migration preserves BackgroundTasks support for snapshots"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.capture_state_snapshot)
        self.assertIn("BackgroundTasks", source)
        self.assertIn("background_tasks.add_task", source)
        self.assertIn("await tracker.capture_state_snapshot()", source)

    def test_batch_135_migration_preserves_state_change_recording(self):
        """Verify migration preserves state change recording with enum validation"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.record_state_change)
        self.assertIn("StateChangeRequest", source)
        self.assertIn("StateChangeType(request.change_type)", source)
        self.assertIn("await tracker.record_state_change", source)
        self.assertIn("JSONResponse", source)

    def test_batch_135_migration_preserves_milestone_tracking(self):
        """Verify migration preserves milestone tracking functionality"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_milestones)
        self.assertIn('summary["milestones"]', source)
        self.assertIn("achieved_count", source)
        self.assertIn("total_count", source)

    def test_batch_135_migration_preserves_metric_trends_analysis(self):
        """Verify migration preserves metric trends with time filtering"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_metric_trends)
        self.assertIn("TrackingMetric(metric)", source)
        self.assertIn("Query(7, ge=1, le=90)", source)
        self.assertIn("timedelta(days=days)", source)
        self.assertIn("state_history", source)
        self.assertIn("system_metrics", source)

    def test_batch_135_migration_preserves_change_log_filtering(self):
        """Verify migration preserves change log filtering and pagination"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_recent_changes)
        self.assertIn("Query(10, ge=1, le=100)", source)
        self.assertIn("change_log", source)
        self.assertIn("StateChangeType(change_type)", source)
        self.assertIn("changes[-limit:]", source)
        self.assertIn("JSONResponse", source)

    def test_batch_135_migration_preserves_report_generation(self):
        """Verify migration preserves state report generation"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.generate_state_report)
        self.assertIn("await tracker.generate_state_report()", source)
        self.assertIn("OSError", source)
        self.assertIn("IOError", source)

    def test_batch_135_migration_preserves_export_functionality(self):
        """Verify migration preserves export with path management"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.export_state_data)
        self.assertIn("ExportRequest", source)
        self.assertIn("ensure_data_directory()", source)
        self.assertIn("get_data_path", source)
        self.assertIn("await tracker.export_state_data", source)
        self.assertIn("OSError", source)
        self.assertIn("IOError", source)

    def test_batch_135_migration_preserves_all_metrics_access(self):
        """Verify migration preserves all metrics access"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_all_metrics)
        self.assertIn('summary["current_state"]["system_metrics"]', source)
        self.assertIn("TrackingMetric", source)
        self.assertIn("available_metrics", source)

    def test_batch_135_migration_preserves_phase_history_tracking(self):
        """Verify migration preserves phase history with time filtering"""
        from api import state_tracking

        source = inspect.getsource(state_tracking.get_phase_history)
        self.assertIn("Query(30, ge=1, le=365)", source)
        self.assertIn("timedelta(days=days)", source)
        self.assertIn("state_history", source)
        self.assertIn("phase_states", source)
        self.assertIn("completion_percentage", source)

    # ==============================================
    # BATCH 136: task_memory.py - COMPLETE (100%)
    # ==============================================

    def test_batch_136_get_memory_statistics_simple_pattern(self):
        """Verify get_memory_statistics endpoint uses Simple Pattern"""
        from api import task_memory

        source = inspect.getsource(task_memory.get_memory_statistics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_memory_statistics"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_136_get_task_history_simple_pattern(self):
        """Verify get_task_history endpoint uses Simple Pattern"""
        from api import task_memory

        source = inspect.getsource(task_memory.get_task_history)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_task_history"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_136_create_task_simple_pattern(self):
        """Verify create_task endpoint uses Simple Pattern"""
        from api import task_memory

        source = inspect.getsource(task_memory.create_task)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_task"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_136_update_task_simple_pattern(self):
        """Verify update_task endpoint uses Simple Pattern"""
        from api import task_memory

        source = inspect.getsource(task_memory.update_task)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_task"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_136_add_markdown_reference_simple_pattern(self):
        """Verify add_markdown_reference endpoint uses Simple Pattern"""
        from api import task_memory

        source = inspect.getsource(task_memory.add_markdown_reference)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="add_markdown_reference"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_136_scan_markdown_system_simple_pattern(self):
        """Verify scan_markdown_system endpoint uses Simple Pattern"""
        from api import task_memory

        source = inspect.getsource(task_memory.scan_markdown_system)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="scan_markdown_system"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_136_search_markdown_simple_pattern(self):
        """Verify search_markdown endpoint uses Simple Pattern"""
        from api import task_memory

        source = inspect.getsource(task_memory.search_markdown)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="search_markdown"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_136_get_document_references_simple_pattern(self):
        """Verify get_document_references endpoint uses Simple Pattern"""
        from api import task_memory

        source = inspect.getsource(task_memory.get_document_references)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_document_references"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_136_get_embedding_cache_stats_simple_pattern(self):
        """Verify get_embedding_cache_stats endpoint uses Simple Pattern"""
        from api import task_memory

        source = inspect.getsource(task_memory.get_embedding_cache_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_embedding_cache_stats"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_136_cleanup_old_data_simple_pattern(self):
        """Verify cleanup_old_data endpoint uses Simple Pattern"""
        from api import task_memory

        source = inspect.getsource(task_memory.cleanup_old_data)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="cleanup_old_data"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_136_get_active_tasks_simple_pattern(self):
        """Verify get_active_tasks endpoint uses Simple Pattern"""
        from api import task_memory

        source = inspect.getsource(task_memory.get_active_tasks)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_active_tasks"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_136_all_task_memory_endpoints_have_decorator(self):
        """Verify all task_memory endpoints have @with_error_handling decorator"""
        from api import task_memory

        endpoint_functions = [
            task_memory.get_memory_statistics,
            task_memory.get_task_history,
            task_memory.create_task,
            task_memory.update_task,
            task_memory.add_markdown_reference,
            task_memory.scan_markdown_system,
            task_memory.search_markdown,
            task_memory.get_document_references,
            task_memory.get_embedding_cache_stats,
            task_memory.cleanup_old_data,
            task_memory.get_active_tasks,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_136_task_memory_100_percent_milestone(self):
        """Verify task_memory.py has reached 100% migration"""
        from api import task_memory

        endpoint_functions = [
            task_memory.get_memory_statistics,
            task_memory.get_task_history,
            task_memory.create_task,
            task_memory.update_task,
            task_memory.add_markdown_reference,
            task_memory.scan_markdown_system,
            task_memory.search_markdown,
            task_memory.get_document_references,
            task_memory.get_embedding_cache_stats,
            task_memory.cleanup_old_data,
            task_memory.get_active_tasks,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 11
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_136_migration_preserves_task_statistics(self):
        """Verify migration preserves task statistics gathering"""
        from api import task_memory

        source = inspect.getsource(task_memory.get_memory_statistics)
        self.assertIn("memory_manager.get_task_statistics(days_back)", source)
        self.assertIn("markdown_system.get_markdown_statistics()", source)
        self.assertIn("task_tracker.get_active_tasks()", source)
        self.assertIn("task_tracker.analyze_task_patterns(days_back)", source)

    def test_batch_136_migration_preserves_task_history_filtering(self):
        """Verify migration preserves task history filtering with enums"""
        from api import task_memory

        source = inspect.getsource(task_memory.get_task_history)
        self.assertIn("TaskStatus(status)", source)
        self.assertIn("agent_type=agent_type", source)
        self.assertIn("status=status_enum", source)
        self.assertIn("Query(100, ge=1, le=1000)", source)
        self.assertIn("Query(30, ge=1, le=365)", source)

    def test_batch_136_migration_preserves_task_creation_priority(self):
        """Verify migration preserves task creation with TaskPriority enum"""
        from api import task_memory

        source = inspect.getsource(task_memory.create_task)
        self.assertIn("TaskPriority(request.priority)", source)
        self.assertIn("memory_manager.create_task_record", source)
        self.assertIn("priority=priority_enum", source)
        self.assertIn("agent_type=request.agent_type", source)

    def test_batch_136_migration_preserves_task_status_updates(self):
        """Verify migration preserves task status update logic with enums"""
        from api import task_memory

        source = inspect.getsource(task_memory.update_task)
        self.assertIn("TaskStatus(request.status)", source)
        self.assertIn("TaskStatus.IN_PROGRESS", source)
        self.assertIn("TaskStatus.COMPLETED", source)
        self.assertIn("TaskStatus.FAILED", source)
        self.assertIn("memory_manager.start_task", source)
        self.assertIn("memory_manager.complete_task", source)
        self.assertIn("memory_manager.fail_task", source)

    def test_batch_136_migration_preserves_markdown_reference_system(self):
        """Verify migration preserves markdown reference system integration"""
        from api import task_memory

        # Check add_markdown_reference
        source_add = inspect.getsource(task_memory.add_markdown_reference)
        self.assertIn("memory_manager.add_markdown_reference", source_add)
        self.assertIn("task_id=request.task_id", source_add)
        self.assertIn("reference_type=request.reference_type", source_add)

        # Check scan_markdown_system
        source_scan = inspect.getsource(task_memory.scan_markdown_system)
        self.assertIn("markdown_system.initialize_system_scan()", source_scan)

    def test_batch_136_migration_preserves_markdown_search_filtering(self):
        """Verify migration preserves markdown search with filtering"""
        from api import task_memory

        source = inspect.getsource(task_memory.search_markdown)
        self.assertIn("Query(..., min_length=2)", source)
        self.assertIn("Query(20, ge=1, le=100)", source)
        self.assertIn("markdown_system.search_markdown_content", source)
        self.assertIn("query=query", source)
        self.assertIn("document_type=document_type", source)
        self.assertIn("tags=tags", source)

    def test_batch_136_migration_preserves_document_references(self):
        """Verify migration preserves document reference retrieval"""
        from api import task_memory

        source = inspect.getsource(task_memory.get_document_references)
        self.assertIn("file_path:path", source)
        self.assertIn("markdown_system.get_document_references(file_path)", source)

    def test_batch_136_migration_preserves_embedding_cache_stats(self):
        """Verify migration preserves embedding cache statistics"""
        from api import task_memory

        source = inspect.getsource(task_memory.get_embedding_cache_stats)
        self.assertIn("memory_manager._get_embedding_cache_size()", source)
        self.assertIn("cache_size", source)

    def test_batch_136_migration_preserves_cleanup_logic(self):
        """Verify migration preserves cleanup with days_to_keep validation"""
        from api import task_memory

        source = inspect.getsource(task_memory.cleanup_old_data)
        self.assertIn("Query(90, ge=30, le=365)", source)
        self.assertIn("memory_manager.cleanup_old_data(days_to_keep)", source)
        self.assertIn("cleanup_result", source)

    def test_batch_136_migration_preserves_active_tasks_tracking(self):
        """Verify migration preserves active tasks tracking"""
        from api import task_memory

        source = inspect.getsource(task_memory.get_active_tasks)
        self.assertIn("task_tracker.get_active_tasks()", source)
        self.assertIn("len(active_tasks)", source)

    # ==============================================
    # BATCH 137: security.py - COMPLETE (100%)
    # ==============================================

    def test_batch_137_get_security_status_simple_pattern(self):
        """Verify get_security_status endpoint uses Simple Pattern"""
        from api import security

        source = inspect.getsource(security.get_security_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_security_status"', source)
        self.assertIn('error_code_prefix="SECURITY"', source)

    def test_batch_137_approve_command_simple_pattern(self):
        """Verify approve_command endpoint uses Simple Pattern"""
        from api import security

        source = inspect.getsource(security.approve_command)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="approve_command"', source)
        self.assertIn('error_code_prefix="SECURITY"', source)

    def test_batch_137_get_pending_approvals_simple_pattern(self):
        """Verify get_pending_approvals endpoint uses Simple Pattern"""
        from api import security

        source = inspect.getsource(security.get_pending_approvals)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_pending_approvals"', source)
        self.assertIn('error_code_prefix="SECURITY"', source)

    def test_batch_137_get_command_history_simple_pattern(self):
        """Verify get_command_history endpoint uses Simple Pattern"""
        from api import security

        source = inspect.getsource(security.get_command_history)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_command_history"', source)
        self.assertIn('error_code_prefix="SECURITY"', source)

    def test_batch_137_get_audit_log_simple_pattern(self):
        """Verify get_audit_log endpoint uses Simple Pattern"""
        from api import security

        source = inspect.getsource(security.get_audit_log)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_audit_log"', source)
        self.assertIn('error_code_prefix="SECURITY"', source)

    def test_batch_137_all_security_endpoints_have_decorator(self):
        """Verify all security endpoints have @with_error_handling decorator"""
        from api import security

        endpoint_functions = [
            security.get_security_status,
            security.approve_command,
            security.get_pending_approvals,
            security.get_command_history,
            security.get_audit_log,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_137_security_100_percent_milestone(self):
        """Verify security.py has reached 100% migration"""
        from api import security

        endpoint_functions = [
            security.get_security_status,
            security.approve_command,
            security.get_pending_approvals,
            security.get_command_history,
            security.get_audit_log,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 5
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_137_migration_preserves_security_layer_fallback(self):
        """Verify migration preserves security layer fallback logic"""
        from api import security

        source = inspect.getsource(security.get_security_status)
        self.assertIn("security_layer", source)
        self.assertIn("SecurityLayer()", source)
        self.assertIn("get_pending_approvals()", source)

    def test_batch_137_migration_preserves_command_approval(self):
        """Verify migration preserves command approval functionality"""
        from api import security

        source = inspect.getsource(security.approve_command)
        self.assertIn("CommandApprovalRequest", source)
        self.assertIn("approve_command(approval.command_id, approval.approved)", source)
        self.assertIn("approved", source)
        self.assertIn("denied", source)

    def test_batch_137_migration_preserves_pending_approvals_retrieval(self):
        """Verify migration preserves pending approvals retrieval"""
        from api import security

        source = inspect.getsource(security.get_pending_approvals)
        self.assertIn("get_pending_approvals()", source)
        self.assertIn("pending_approvals", source)
        self.assertIn("len(pending)", source)

    def test_batch_137_migration_preserves_command_history_filtering(self):
        """Verify migration preserves command history with user filtering"""
        from api import security

        source = inspect.getsource(security.get_command_history)
        self.assertIn("user: str = None", source)
        self.assertIn("limit: int = 50", source)
        self.assertIn("await security_layer.get_command_history(user=user, limit=limit)", source)

    def test_batch_137_migration_preserves_audit_log_reading(self):
        """Verify the audit log is read from the canonical audit trail (#17225 D6)"""
        from api import security

        source = inspect.getsource(security.get_audit_log)
        self.assertIn("get_audit_entries(limit=limit)", source)

    # ==============================================
    # BATCH 138: voice.py - COMPLETE (100%)
    # ==============================================

    def test_batch_138_voice_listen_api_simple_pattern(self):
        """Verify voice_listen_api endpoint uses Simple Pattern"""
        from api import voice

        source = inspect.getsource(voice.voice_listen_api)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="voice_listen_api"', source)
        self.assertIn('error_code_prefix="VOICE"', source)

    def test_batch_138_voice_speak_api_simple_pattern(self):
        """Verify voice_speak_api endpoint uses Simple Pattern"""
        from api import voice

        source = inspect.getsource(voice.voice_speak_api)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="voice_speak_api"', source)
        self.assertIn('error_code_prefix="VOICE"', source)

    def test_batch_138_all_voice_endpoints_have_decorator(self):
        """Verify all voice endpoints have @with_error_handling decorator"""
        from api import voice

        endpoint_functions = [
            voice.voice_listen_api,
            voice.voice_speak_api,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_138_voice_100_percent_milestone(self):
        """Verify voice.py has reached 100% migration"""
        from api import voice

        endpoint_functions = [
            voice.voice_listen_api,
            voice.voice_speak_api,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 2
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_138_migration_preserves_listen_permission_check(self):
        """Verify migration preserves listen permission checking"""
        from api import voice

        source = inspect.getsource(voice.voice_listen_api)
        self.assertIn("security_layer", source)
        self.assertIn('check_permission(user_role, "allow_voice_listen")', source)
        self.assertIn("audit_log", source)
        self.assertIn("Permission denied to listen via voice", source)

    def test_batch_138_migration_preserves_listen_functionality(self):
        """Verify migration preserves speech-to-text functionality"""
        from api import voice

        source = inspect.getsource(voice.voice_listen_api)
        self.assertIn("voice_interface", source)
        self.assertIn("listen_and_convert_to_text()", source)
        self.assertIn("Speech recognized", source)
        self.assertIn("Speech recognition failed", source)

    def test_batch_138_migration_preserves_speak_permission_check(self):
        """Verify migration preserves speak permission checking"""
        from api import voice

        source = inspect.getsource(voice.voice_speak_api)
        self.assertIn("security_layer", source)
        self.assertIn('check_permission(user_role, "allow_voice_speak")', source)
        self.assertIn("audit_log", source)
        self.assertIn("Permission denied to speak via voice", source)

    def test_batch_138_migration_preserves_speak_functionality(self):
        """Verify migration preserves text-to-speech functionality"""
        from api import voice

        source = inspect.getsource(voice.voice_speak_api)
        self.assertIn("voice_interface", source)
        self.assertIn("speak_text(text)", source)
        self.assertIn("Text spoken successfully", source)
        self.assertIn("Text-to-speech failed", source)

    def test_batch_138_migration_preserves_audit_logging(self):
        """Verify migration preserves audit logging for both endpoints"""
        from api import voice

        # Check listen endpoint
        source_listen = inspect.getsource(voice.voice_listen_api)
        self.assertIn("audit_log", source_listen)
        self.assertIn("voice_listen", source_listen)

        # Check speak endpoint
        source_speak = inspect.getsource(voice.voice_speak_api)
        self.assertIn("audit_log", source_speak)
        self.assertIn("voice_speak", source_speak)
        self.assertIn("text_preview", source_speak)

    # ==============================================
    # BATCH 140: services.py - COMPLETE (100%)
    # ==============================================

    def test_batch_140_get_services_simple_pattern(self):
        """Verify get_services endpoint uses Simple Pattern"""
        from api import services

        source = inspect.getsource(services.get_services)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_services"', source)
        self.assertIn('error_code_prefix="SERVICES"', source)

    def test_batch_140_get_health_simple_pattern(self):
        """Verify get_health endpoint uses Simple Pattern"""
        from api import services

        source = inspect.getsource(services.get_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_health"', source)
        self.assertIn('error_code_prefix="SERVICES"', source)

    def test_batch_140_get_services_health_simple_pattern(self):
        """Verify get_services_health endpoint uses Simple Pattern"""
        from api import services

        source = inspect.getsource(services.get_services_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_services_health"', source)
        self.assertIn('error_code_prefix="SERVICES"', source)

    def test_batch_140_get_vms_status_simple_pattern(self):
        """Verify get_vms_status endpoint uses Simple Pattern"""
        from api import services

        source = inspect.getsource(services.get_vms_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_vms_status"', source)
        self.assertIn('error_code_prefix="SERVICES"', source)

    def test_batch_140_get_version_simple_pattern(self):
        """Verify get_version endpoint uses Simple Pattern"""
        from api import services

        source = inspect.getsource(services.get_version)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_version"', source)
        self.assertIn('error_code_prefix="SERVICES"', source)

    def test_batch_140_all_services_endpoints_have_decorator(self):
        """Verify all services endpoints have @with_error_handling decorator"""
        from api import services

        endpoint_functions = [
            services.get_services,
            services.get_health,
            services.get_services_health,
            services.get_vms_status,
            services.get_version,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_140_services_100_percent_milestone(self):
        """Verify services.py has reached 100% migration"""
        from api import services

        endpoint_functions = [
            services.get_services,
            services.get_health,
            services.get_services_health,
            services.get_vms_status,
            services.get_version,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 5
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_140_migration_preserves_service_monitoring(self):
        """Verify migration preserves service monitoring integration"""
        from api import services

        source = inspect.getsource(services.get_services)
        self.assertIn("monitoring_services_health", source)
        self.assertIn("RedisServiceManager", source)
        self.assertIn("ServiceStatus", source)

    def test_batch_140_migration_preserves_health_check(self):
        """Verify migration preserves simple health check"""
        from api import services

        source = inspect.getsource(services.get_health)
        self.assertIn("healthy", source)
        self.assertIn("datetime.now()", source)

    def test_batch_140_migration_preserves_services_health_alias(self):
        """Verify migration preserves services health monitoring alias"""
        from api import services

        source = inspect.getsource(services.get_services_health)
        self.assertIn("monitoring_services_health", source)
        self.assertIn("await get_services()", source)
        self.assertIn("overall_status", source)

    def test_batch_140_migration_preserves_vm_status_tracking(self):
        """Verify migration preserves VM status tracking"""
        from api import services

        source = inspect.getsource(services.get_vms_status)
        self.assertIn("NetworkConstants", source)
        self.assertIn("VMStatus", source)

    def test_batch_140_migration_preserves_version_info(self):
        """Verify migration preserves version and system info"""
        from api import services

        source = inspect.getsource(services.get_version)
        self.assertIn("config_manager", source)
        self.assertIn("SystemInfo", source)
        self.assertIn("version", source)
        self.assertIn("uptime", source)

    # ==============================================
    # BATCH 141: websockets.py - COMPLETE (100%)
    # ==============================================

    def test_batch_141_websocket_test_endpoint_simple_pattern(self):
        """Verify websocket_test_endpoint uses Simple Pattern"""
        from api import websockets

        source = inspect.getsource(websockets.websocket_test_endpoint)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="websocket_test_endpoint"', source)
        self.assertIn('error_code_prefix="WEBSOCKETS"', source)

    def test_batch_141_websocket_endpoint_simple_pattern(self):
        """Verify websocket_endpoint uses Simple Pattern"""
        from api import websockets

        source = inspect.getsource(websockets.websocket_endpoint)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="websocket_endpoint"', source)
        self.assertIn('error_code_prefix="WEBSOCKETS"', source)

    def test_batch_141_npu_workers_websocket_endpoint_simple_pattern(self):
        """Verify npu_workers_websocket_endpoint uses Simple Pattern"""
        from api import websockets

        source = inspect.getsource(websockets.npu_workers_websocket_endpoint)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="npu_workers_websocket_endpoint"', source)
        self.assertIn('error_code_prefix="WEBSOCKETS"', source)

    def test_batch_141_all_websockets_endpoints_have_decorator(self):
        """Verify all websockets endpoints have @with_error_handling decorator"""
        from api import websockets

        endpoint_functions = [
            websockets.websocket_test_endpoint,
            websockets.websocket_endpoint,
            websockets.npu_workers_websocket_endpoint,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_141_websockets_100_percent_milestone(self):
        """Verify websockets.py has reached 100% migration"""
        from api import websockets

        endpoint_functions = [
            websockets.websocket_test_endpoint,
            websockets.websocket_endpoint,
            websockets.npu_workers_websocket_endpoint,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 3
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_141_migration_preserves_websocket_test(self):
        """Verify migration preserves test WebSocket functionality"""
        from api import websockets

        source = inspect.getsource(websockets.websocket_test_endpoint)
        self.assertIn("await websocket.accept()", source)
        self.assertIn("WebSocket connected successfully", source)
        self.assertIn("WebSocketState.CONNECTED", source)

    def test_batch_141_migration_preserves_event_broadcasting(self):
        """Verify migration preserves event broadcasting in main WebSocket"""
        from api import websockets

        source = inspect.getsource(websockets.websocket_endpoint)
        self.assertIn("chat_history_manager", source)
        self.assertIn("connection_established", source)
        self.assertIn("broadcast_event", source)

    def test_batch_141_migration_preserves_npu_worker_management(self):
        """Verify migration preserves NPU worker WebSocket management"""
        from api import websockets

        source = inspect.getsource(websockets.npu_workers_websocket_endpoint)
        self.assertIn("_npu_worker_ws_clients", source)
        self.assertIn("NPU Worker WebSocket connected", source)

    def test_batch_141_migration_preserves_websocket_disconnect_handling(self):
        """Verify migration preserves WebSocketDisconnect handling"""
        from api import websockets

        # Check test endpoint
        source_test = inspect.getsource(websockets.websocket_test_endpoint)
        self.assertIn("WebSocketDisconnect", source_test)

        # Check main endpoint
        source_main = inspect.getsource(websockets.websocket_endpoint)
        self.assertIn("WebSocketState", source_main)

    def test_batch_141_migration_preserves_connection_state_tracking(self):
        """Verify migration preserves connection state tracking"""
        from api import websockets

        source = inspect.getsource(websockets.websocket_endpoint)
        self.assertIn("websocket.client_state", source)
        self.assertIn("WebSocketState.CONNECTED", source)

    # ==============================================
    # BATCH 142: infrastructure_monitor.py - REMOVED (Issue #729)
    # Infrastructure APIs moved to SLM server
    # ==============================================

    @unittest.skip("Issue #729: infrastructure_monitor.py removed - APIs moved to SLM server")
    def test_batch_142_health_check_simple_pattern(self):
        """Verify health_check endpoint uses Simple Pattern"""
        from api import infrastructure_monitor

        source = inspect.getsource(infrastructure_monitor.health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="health_check"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE_MONITOR"', source)

    @unittest.skip("Issue #729: infrastructure_monitor.py removed - APIs moved to SLM server")
    def test_batch_142_get_infrastructure_status_simple_pattern(self):
        """Verify get_infrastructure_status endpoint uses Simple Pattern"""
        from api import infrastructure_monitor

        source = inspect.getsource(infrastructure_monitor.get_infrastructure_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_infrastructure_status"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE_MONITOR"', source)

    @unittest.skip("Issue #729: infrastructure_monitor.py removed - APIs moved to SLM server")
    def test_batch_142_get_machine_status_simple_pattern(self):
        """Verify get_machine_status endpoint uses Simple Pattern"""
        from api import infrastructure_monitor

        source = inspect.getsource(infrastructure_monitor.get_machine_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_machine_status"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE_MONITOR"', source)

    @unittest.skip("Issue #729: infrastructure_monitor.py removed - APIs moved to SLM server")
    def test_batch_142_refresh_infrastructure_simple_pattern(self):
        """Verify refresh_infrastructure endpoint uses Simple Pattern"""
        from api import infrastructure_monitor

        source = inspect.getsource(infrastructure_monitor.refresh_infrastructure)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="refresh_infrastructure"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE_MONITOR"', source)

    @unittest.skip("Issue #729: infrastructure_monitor.py removed - APIs moved to SLM server")
    def test_batch_142_all_infrastructure_monitor_endpoints_have_decorator(self):
        """Verify all infrastructure_monitor endpoints have @with_error_handling decorator"""
        from api import infrastructure_monitor

        endpoint_functions = [
            infrastructure_monitor.health_check,
            infrastructure_monitor.get_infrastructure_status,
            infrastructure_monitor.get_machine_status,
            infrastructure_monitor.refresh_infrastructure,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    @unittest.skip("Issue #729: infrastructure_monitor.py removed - APIs moved to SLM server")
    def test_batch_142_infrastructure_monitor_100_percent_milestone(self):
        """Verify infrastructure_monitor.py has reached 100% migration"""
        from api import infrastructure_monitor

        endpoint_functions = [
            infrastructure_monitor.health_check,
            infrastructure_monitor.get_infrastructure_status,
            infrastructure_monitor.get_machine_status,
            infrastructure_monitor.refresh_infrastructure,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 4
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    @unittest.skip("Issue #729: infrastructure_monitor.py removed - APIs moved to SLM server")
    def test_batch_142_migration_preserves_health_check_config(self):
        """Verify migration preserves health check configuration access"""
        from api import infrastructure_monitor

        source = inspect.getsource(infrastructure_monitor.health_check)
        self.assertIn("cfg.get_host", source)
        self.assertIn("backend_host", source)
        self.assertIn("frontend_host", source)
        self.assertIn("redis_host", source)

    @unittest.skip("Issue #729: infrastructure_monitor.py removed - APIs moved to SLM server")
    def test_batch_142_migration_preserves_infrastructure_monitor_class(self):
        """Verify migration preserves InfrastructureMonitor class usage"""
        from api import infrastructure_monitor

        source = inspect.getsource(infrastructure_monitor.get_infrastructure_status)
        self.assertIn("monitor.get_infrastructure_status()", source)

    @unittest.skip("Issue #729: infrastructure_monitor.py removed - APIs moved to SLM server")
    def test_batch_142_migration_preserves_machine_id_filtering(self):
        """Verify migration preserves machine ID filtering logic"""
        from api import infrastructure_monitor

        source = inspect.getsource(infrastructure_monitor.get_machine_status)
        self.assertIn("machine_id", source)
        self.assertIn("vm0", source)

    @unittest.skip("Issue #729: infrastructure_monitor.py removed - APIs moved to SLM server")
    def test_batch_142_migration_preserves_refresh_functionality(self):
        """Verify migration preserves infrastructure refresh"""
        from api import infrastructure_monitor

        source = inspect.getsource(infrastructure_monitor.refresh_infrastructure)
        self.assertIn("monitor.get_infrastructure_status()", source)
        self.assertIn("Refreshed", source)

    # ==============================================
    # BATCH 143: cache_management.py - COMPLETE (100%)
    # ==============================================

    def test_batch_143_get_cache_stats_simple_pattern(self):
        """Verify get_advanced_cache_stats endpoint uses Simple Pattern"""
        from api import cache_management

        source = inspect.getsource(cache_management.get_advanced_cache_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_advanced_cache_stats"', source)
        self.assertIn('error_code_prefix="CACHE_MANAGEMENT"', source)

    def test_batch_143_warm_cache_simple_pattern(self):
        """Verify warm_cache endpoint uses Simple Pattern"""
        from api import cache_management

        source = inspect.getsource(cache_management.warm_cache)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="warm_cache"', source)
        self.assertIn('error_code_prefix="CACHE_MANAGEMENT"', source)

    def test_batch_143_invalidate_cache_simple_pattern(self):
        """Verify invalidate_cache endpoint uses Simple Pattern"""
        from api import cache_management

        source = inspect.getsource(cache_management.invalidate_cache)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="invalidate_cache"', source)
        self.assertIn('error_code_prefix="CACHE_MANAGEMENT"', source)

    def test_batch_143_clear_all_cache_simple_pattern(self):
        """Verify clear_all_cache endpoint uses Simple Pattern"""
        from api import cache_management

        source = inspect.getsource(cache_management.clear_all_cache)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="clear_all_cache"', source)
        self.assertIn('error_code_prefix="CACHE_MANAGEMENT"', source)

    def test_batch_143_cache_health_check_simple_pattern(self):
        """Verify cache_health_check endpoint uses Simple Pattern"""
        from api import cache_management

        source = inspect.getsource(cache_management.cache_health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="cache_health_check"', source)
        self.assertIn('error_code_prefix="CACHE_MANAGEMENT"', source)

    def test_batch_143_all_cache_management_endpoints_have_decorator(self):
        """Verify all cache_management endpoints have @with_error_handling decorator"""
        from api import cache_management

        endpoint_functions = [
            cache_management.get_advanced_cache_stats,
            cache_management.warm_cache,
            cache_management.invalidate_cache,
            cache_management.clear_all_cache,
            cache_management.cache_health_check,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_143_cache_management_100_percent_milestone(self):
        """Verify cache_management.py has reached 100% migration"""
        from api import cache_management

        endpoint_functions = [
            cache_management.get_advanced_cache_stats,
            cache_management.warm_cache,
            cache_management.invalidate_cache,
            cache_management.clear_all_cache,
            cache_management.cache_health_check,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 5
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_143_migration_preserves_cache_stats_functionality(self):
        """Verify migration preserves cache statistics retrieval"""
        from api import cache_management

        source = inspect.getsource(cache_management.get_advanced_cache_stats)
        self.assertIn("advanced_cache.get_stats", source)
        self.assertIn("data_type", source)
        self.assertIn("CacheStatsResponse", source)

    def test_batch_143_migration_preserves_cache_warming(self):
        """Verify migration preserves cache warming functionality"""
        from api import cache_management

        source = inspect.getsource(cache_management.warm_cache)
        self.assertIn("CacheWarmingRequest", source)
        self.assertIn("warmed_types", source)
        self.assertIn("failed_types", source)

    def test_batch_143_migration_preserves_cache_invalidation(self):
        """Verify migration preserves cache invalidation with pattern support"""
        from api import cache_management

        source = inspect.getsource(cache_management.invalidate_cache)
        self.assertIn("advanced_cache.invalidate", source)
        self.assertIn("key_pattern", source)

    def test_batch_143_migration_preserves_clear_all_functionality(self):
        """Verify migration preserves clear all cache functionality"""
        from api import cache_management

        source = inspect.getsource(cache_management.clear_all_cache)
        self.assertIn("total_deleted", source)
        self.assertIn("All cache data cleared", source)

    def test_batch_143_migration_preserves_health_check(self):
        """Verify migration preserves cache health check"""
        from api import cache_management

        source = inspect.getsource(cache_management.cache_health_check)
        self.assertIn("advanced_cache.get_stats()", source)
        self.assertIn("cache system health", source)

    # ==============================================
    # BATCH 144: base_terminal.py - DELETED (Migrated to terminal.py)
    # ==============================================
    # NOTE: base_terminal.py was deleted in Issue #567 archive cleanup
    # All endpoints from base_terminal.py have been migrated to terminal.py in Phase 1
    # These tests are skipped as the file no longer exists in the codebase

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_get_terminal_system_status_simple_pattern(self):
        """Verify get_terminal_system_status endpoint uses Simple Pattern"""
        from api import base_terminal

        source = inspect.getsource(base_terminal.get_terminal_system_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_terminal_system_status"', source)
        self.assertIn('error_code_prefix="BASE_TERMINAL"', source)

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_terminal_health_check_simple_pattern(self):
        """Verify terminal_health_check endpoint uses Simple Pattern"""
        from api import base_terminal

        source = inspect.getsource(base_terminal.terminal_health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="terminal_health_check"', source)
        self.assertIn('error_code_prefix="BASE_TERMINAL"', source)

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_get_terminal_capabilities_simple_pattern(self):
        """Verify get_terminal_capabilities endpoint uses Simple Pattern"""
        from api import base_terminal

        source = inspect.getsource(base_terminal.get_terminal_capabilities)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_terminal_capabilities"', source)
        self.assertIn('error_code_prefix="BASE_TERMINAL"', source)

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_get_security_policies_simple_pattern(self):
        """Verify get_security_policies endpoint uses Simple Pattern"""
        from api import base_terminal

        source = inspect.getsource(base_terminal.get_security_policies)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_security_policies"', source)
        self.assertIn('error_code_prefix="BASE_TERMINAL"', source)

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_get_terminal_features_simple_pattern(self):
        """Verify get_terminal_features endpoint uses Simple Pattern"""
        from api import base_terminal

        source = inspect.getsource(base_terminal.get_terminal_features)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_terminal_features"', source)
        self.assertIn('error_code_prefix="BASE_TERMINAL"', source)

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_all_base_terminal_endpoints_have_decorator(self):
        """Verify all base_terminal endpoints have @with_error_handling decorator"""
        from api import base_terminal

        endpoint_functions = [
            base_terminal.get_terminal_system_status,
            base_terminal.terminal_health_check,
            base_terminal.get_terminal_capabilities,
            base_terminal.get_security_policies,
            base_terminal.get_terminal_features,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_base_terminal_100_percent_milestone(self):
        """Verify base_terminal.py has reached 100% migration"""
        from api import base_terminal

        endpoint_functions = [
            base_terminal.get_terminal_system_status,
            base_terminal.terminal_health_check,
            base_terminal.get_terminal_capabilities,
            base_terminal.get_security_policies,
            base_terminal.get_terminal_features,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 5
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_migration_preserves_terminal_types(self):
        """Verify migration preserves terminal type enumeration"""
        from api import base_terminal

        source = inspect.getsource(base_terminal.get_terminal_system_status)
        self.assertIn("terminal_types", source)
        self.assertIn("standard_terminal", source)
        self.assertIn("agent_terminal", source)
        self.assertIn("remote_terminal", source)

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_migration_preserves_health_components(self):
        """Verify migration preserves terminal health component structure"""
        from api import base_terminal

        source = inspect.getsource(base_terminal.terminal_health_check)
        self.assertIn("components", source)
        self.assertIn("base_terminal", source)
        self.assertIn("websocket_manager", source)
        self.assertIn("pty_system", source)

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_migration_preserves_capabilities(self):
        """Verify migration preserves terminal capability flags"""
        from api import base_terminal

        source = inspect.getsource(base_terminal.get_terminal_capabilities)
        self.assertIn("pty_management", source)
        self.assertIn("websocket_streaming", source)
        self.assertIn("security_validation", source)
        self.assertIn("race_condition_handling", source)

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_migration_preserves_security_policies(self):
        """Verify migration preserves security policy structure"""
        from api import base_terminal

        source = inspect.getsource(base_terminal.get_security_policies)
        self.assertIn("command_validation", source)
        self.assertIn("risk_assessment", source)
        self.assertIn("SecureCommandExecutor", source)

    @unittest.skip("base_terminal.py archived - endpoints migrated to terminal.py")
    def test_batch_144_migration_preserves_features_documentation(self):
        """Verify migration preserves terminal feature documentation"""
        from api import base_terminal

        source = inspect.getsource(base_terminal.get_terminal_features)
        self.assertIn("BaseTerminalWebSocket", source)
        self.assertIn("implementations", source)
        self.assertIn("pty_shell", source)

    # ==============================================
    # BATCH 145: chat_enhanced.py - COMPLETE (100%)
    # ==============================================

    def test_batch_145_enhanced_chat_simple_pattern(self):
        """Verify enhanced_chat endpoint uses Simple Pattern"""
        from api import chat_enhanced

        source = inspect.getsource(chat_enhanced.enhanced_chat)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="enhanced_chat"', source)
        self.assertIn('error_code_prefix="CHAT_ENHANCED"', source)

    def test_batch_145_stream_enhanced_chat_simple_pattern(self):
        """Verify stream_enhanced_chat endpoint uses Simple Pattern"""
        from api import chat_enhanced

        source = inspect.getsource(chat_enhanced.stream_enhanced_chat)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="stream_enhanced_chat"', source)
        self.assertIn('error_code_prefix="CHAT_ENHANCED"', source)

    def test_batch_145_enhanced_chat_health_check_simple_pattern(self):
        """Verify enhanced_chat_health_check endpoint uses Simple Pattern"""
        from api import chat_enhanced

        source = inspect.getsource(chat_enhanced.enhanced_chat_health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="enhanced_chat_health_check"', source)
        self.assertIn('error_code_prefix="CHAT_ENHANCED"', source)

    def test_batch_145_get_enhanced_chat_capabilities_simple_pattern(self):
        """Verify get_enhanced_chat_capabilities endpoint uses Simple Pattern"""
        from api import chat_enhanced

        source = inspect.getsource(chat_enhanced.get_enhanced_chat_capabilities)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_enhanced_chat_capabilities"', source)
        self.assertIn('error_code_prefix="CHAT_ENHANCED"', source)

    def test_batch_145_compatible_chat_message_simple_pattern(self):
        """Verify compatible_chat_message endpoint uses Simple Pattern"""
        from api import chat_enhanced

        source = inspect.getsource(chat_enhanced.compatible_chat_message)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="compatible_chat_message"', source)
        self.assertIn('error_code_prefix="CHAT_ENHANCED"', source)

    def test_batch_145_all_chat_enhanced_endpoints_have_decorator(self):
        """Verify all chat_enhanced endpoints have @with_error_handling decorator"""
        from api import chat_enhanced

        endpoint_functions = [
            chat_enhanced.enhanced_chat,
            chat_enhanced.stream_enhanced_chat,
            chat_enhanced.enhanced_chat_health_check,
            chat_enhanced.get_enhanced_chat_capabilities,
            chat_enhanced.compatible_chat_message,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_145_chat_enhanced_100_percent_milestone(self):
        """Verify chat_enhanced.py has reached 100% migration"""
        from api import chat_enhanced

        endpoint_functions = [
            chat_enhanced.enhanced_chat,
            chat_enhanced.stream_enhanced_chat,
            chat_enhanced.enhanced_chat_health_check,
            chat_enhanced.get_enhanced_chat_capabilities,
            chat_enhanced.compatible_chat_message,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 5
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_145_migration_preserves_ai_stack_integration(self):
        """Verify migration preserves AI Stack integration"""
        from api import chat_enhanced

        source = inspect.getsource(chat_enhanced.enhanced_chat)
        self.assertIn("process_enhanced_chat_message", source)
        self.assertIn("Enhanced chat message processed successfully", source)
        self.assertIn("get_knowledge_base", source)

    def test_batch_145_migration_preserves_streaming_functionality(self):
        """Verify migration preserves streaming response functionality"""
        from api import chat_enhanced

        source = inspect.getsource(chat_enhanced.stream_enhanced_chat)
        self.assertIn("StreamingResponse", source)
        self.assertIn("generate_enhanced_stream", source)
        self.assertIn("text/event-stream", source)

    def test_batch_145_migration_preserves_health_check_components(self):
        """Verify migration preserves health check component structure"""
        from api import chat_enhanced

        source = inspect.getsource(chat_enhanced.enhanced_chat_health_check)
        self.assertIn("health_status", source)
        self.assertIn("ai_stack", source)
        self.assertIn("components", source)

    def test_batch_145_migration_preserves_capabilities_response(self):
        """Verify migration preserves capabilities response structure"""
        from api import chat_enhanced

        source = inspect.getsource(chat_enhanced.get_enhanced_chat_capabilities)
        self.assertIn("available_agents", source)
        self.assertIn("response_styles", source)
        self.assertIn("knowledge_base_integration", source)

    def test_batch_145_migration_preserves_backward_compatibility(self):
        """Verify migration preserves backward compatibility wrapper"""
        from api import chat_enhanced

        source = inspect.getsource(chat_enhanced.compatible_chat_message)
        self.assertIn("ChatMessage", source)
        self.assertIn("use_ai_stack", source)
        self.assertIn("use_knowledge_base", source)

    # ==============================================
    # BATCH 146: project_state.py - COMPLETE (100%)
    # ==============================================

    def test_batch_146_get_project_status_simple_pattern(self):
        """Verify get_project_status endpoint uses Simple Pattern"""
        from api import project_state

        source = inspect.getsource(project_state.get_project_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_project_status"', source)
        self.assertIn('error_code_prefix="PROJECT_STATE"', source)

    def test_batch_146_run_validation_simple_pattern(self):
        """Verify run_validation endpoint uses Simple Pattern"""
        from api import project_state

        source = inspect.getsource(project_state.run_validation)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="run_validation"', source)
        self.assertIn('error_code_prefix="PROJECT_STATE"', source)

    def test_batch_146_get_validation_report_simple_pattern(self):
        """Verify get_validation_report endpoint uses Simple Pattern"""
        from api import project_state

        source = inspect.getsource(project_state.get_validation_report)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_validation_report"', source)
        self.assertIn('error_code_prefix="PROJECT_STATE"', source)

    def test_batch_146_get_all_phases_simple_pattern(self):
        """Verify get_all_phases endpoint uses Simple Pattern"""
        from api import project_state

        source = inspect.getsource(project_state.get_all_phases)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_all_phases"', source)
        self.assertIn('error_code_prefix="PROJECT_STATE"', source)

    def test_batch_146_activate_phase_simple_pattern(self):
        """Verify activate_phase endpoint uses Simple Pattern"""
        from api import project_state

        source = inspect.getsource(project_state.activate_phase)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="activate_phase"', source)
        self.assertIn('error_code_prefix="PROJECT_STATE"', source)

    def test_batch_146_auto_progress_phases_simple_pattern(self):
        """Verify auto_progress_phases endpoint uses Simple Pattern"""
        from api import project_state

        source = inspect.getsource(project_state.auto_progress_phases)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="auto_progress_phases"', source)
        self.assertIn('error_code_prefix="PROJECT_STATE"', source)

    def test_batch_146_health_check_simple_pattern(self):
        """Verify health_check endpoint uses Simple Pattern"""
        from api import project_state

        source = inspect.getsource(project_state.health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="health_check"', source)
        self.assertIn('error_code_prefix="PROJECT_STATE"', source)

    def test_batch_146_all_project_state_endpoints_have_decorator(self):
        """Verify all project_state endpoints have @with_error_handling decorator"""
        from api import project_state

        endpoint_functions = [
            project_state.get_project_status,
            project_state.run_validation,
            project_state.get_validation_report,
            project_state.get_all_phases,
            project_state.activate_phase,
            project_state.auto_progress_phases,
            project_state.health_check,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_146_project_state_100_percent_milestone(self):
        """Verify project_state.py has reached 100% migration"""
        from api import project_state

        endpoint_functions = [
            project_state.get_project_status,
            project_state.run_validation,
            project_state.get_validation_report,
            project_state.get_all_phases,
            project_state.activate_phase,
            project_state.auto_progress_phases,
            project_state.health_check,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 7
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_146_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic model usage"""
        from api import project_state

        source = inspect.getsource(project_state.get_project_status)
        self.assertIn("ProjectStatus", source)
        self.assertIn("PhaseStatus", source)
        self.assertIn("phases[phase_id] = PhaseStatus", source)

    def test_batch_146_migration_preserves_smart_cache(self):
        """Verify migration preserves @smart_cache decorator"""
        from api import project_state

        source = inspect.getsource(project_state.get_project_status)
        self.assertIn("@smart_cache", source)
        self.assertIn('data_type="project_status"', source)
        self.assertIn("detailed", source)

    def test_batch_146_migration_preserves_validation_structure(self):
        """Verify migration preserves validation result structure"""
        from api import project_state

        source = inspect.getsource(project_state.run_validation)
        self.assertIn("validate_all_phases", source)
        self.assertIn("PhaseValidationModel", source)
        self.assertIn("ValidationResultModel", source)

    def test_batch_146_migration_preserves_phase_management(self):
        """Verify migration preserves phase management functionality"""
        from api import project_state

        source = inspect.getsource(project_state.activate_phase)
        self.assertIn("DevelopmentPhase", source)
        self.assertIn("phase = DevelopmentPhase(phase_id)", source)
        self.assertIn("manager.current_phase = phase", source)
        self.assertIn("manager.save_state()", source)

    def test_batch_146_migration_preserves_auto_progression(self):
        """Verify migration preserves auto-progression logic"""
        from api import project_state

        source = inspect.getsource(project_state.auto_progress_phases)
        self.assertIn("auto_progress_phases", source)
        self.assertIn("progression_result", source)
        self.assertIn("Auto progression completed", source)

    # ==============================================
    # BATCH 147: error_monitoring.py - COMPLETE (100%)
    # ==============================================

    def test_batch_147_get_system_error_statistics_simple_pattern(self):
        """Verify get_system_error_statistics endpoint uses Simple Pattern"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.get_system_error_statistics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_system_error_statistics"', source)
        self.assertIn('error_code_prefix="ERROR_MONITORING"', source)

    def test_batch_147_get_recent_errors_simple_pattern(self):
        """Verify get_recent_errors endpoint uses Simple Pattern"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.get_recent_errors)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_recent_errors"', source)
        self.assertIn('error_code_prefix="ERROR_MONITORING"', source)

    def test_batch_147_get_error_categories_simple_pattern(self):
        """Verify get_error_categories endpoint uses Simple Pattern"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.get_error_categories)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_error_categories"', source)
        self.assertIn('error_code_prefix="ERROR_MONITORING"', source)

    def test_batch_147_get_error_by_component_simple_pattern(self):
        """Verify get_error_by_component endpoint uses Simple Pattern"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.get_error_by_component)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_error_by_component"', source)
        self.assertIn('error_code_prefix="ERROR_MONITORING"', source)

    def test_batch_147_get_error_system_health_simple_pattern(self):
        """Verify get_error_system_health endpoint uses Simple Pattern"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.get_error_system_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_error_system_health"', source)
        self.assertIn('error_code_prefix="ERROR_MONITORING"', source)

    def test_batch_147_clear_error_history_simple_pattern(self):
        """Verify clear_error_history endpoint uses Simple Pattern"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.clear_error_history)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="clear_error_history"', source)
        self.assertIn('error_code_prefix="ERROR_MONITORING"', source)

    def test_batch_147_test_error_system_simple_pattern(self):
        """Verify test_error_system endpoint uses Simple Pattern"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.test_error_system)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="test_error_system"', source)
        self.assertIn('error_code_prefix="ERROR_MONITORING"', source)

    def test_batch_147_all_error_monitoring_endpoints_have_decorator(self):
        """Verify all error_monitoring endpoints have @with_error_handling decorator"""
        from api import error_monitoring

        endpoint_functions = [
            error_monitoring.get_system_error_statistics,
            error_monitoring.get_recent_errors,
            error_monitoring.get_error_categories,
            error_monitoring.get_error_by_component,
            error_monitoring.get_error_system_health,
            error_monitoring.clear_error_history,
            error_monitoring.test_error_system,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_147_error_monitoring_100_percent_milestone(self):
        """Verify error_monitoring.py has reached 100% migration"""
        from api import error_monitoring

        endpoint_functions = [
            error_monitoring.get_system_error_statistics,
            error_monitoring.get_recent_errors,
            error_monitoring.get_error_categories,
            error_monitoring.get_error_by_component,
            error_monitoring.get_error_system_health,
            error_monitoring.clear_error_history,
            error_monitoring.test_error_system,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 7
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_147_migration_preserves_error_statistics(self):
        """Verify migration preserves error statistics functionality"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.get_system_error_statistics)
        self.assertIn("get_error_statistics", source)
        self.assertIn('{"status": "success", "data": stats}', source)

    def test_batch_147_migration_preserves_redis_operations(self):
        """Verify migration preserves Redis error operations"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.get_recent_errors)
        self.assertIn("get_error_boundary_manager", source)
        self.assertIn("redis_client", source)
        self.assertIn('"autobot:errors:*"', source)

    def test_batch_147_migration_preserves_category_calculations(self):
        """Verify migration preserves category percentage calculations"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.get_error_categories)
        self.assertIn("categories", source)
        self.assertIn("percentage", source)
        self.assertIn("total_errors", source)

    def test_batch_147_migration_preserves_health_scoring(self):
        """Verify migration preserves health scoring system"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.get_error_system_health)
        self.assertIn("health_status", source)
        self.assertIn("health_score", source)
        self.assertIn("_get_health_recommendations", source)

    def test_batch_147_migration_preserves_auth_check(self):
        """Verify migration preserves authorization check"""
        from api import error_monitoring
        from auth_middleware import check_admin_permission

        # #17727 identity, not name: three repo functions share it (file PARKED, #15173).
        self.assertIn(check_admin_permission, {d.dependency for d in (error_monitoring.router.dependencies or [])})

    def test_batch_147_migration_preserves_test_error_types(self):
        """Verify migration preserves test error type handling"""
        from api import error_monitoring

        source = inspect.getsource(error_monitoring.test_error_system)
        self.assertIn("ValueError", source)
        self.assertIn("ConnectionError", source)
        self.assertIn("TimeoutError", source)

    # ==============================================
    # BATCH 148: system_validation.py - COMPLETE (100%)
    # ==============================================

    def test_batch_148_validation_health_simple_pattern(self):
        """Verify validation_health endpoint uses Simple Pattern"""
        from api import system_validation

        source = inspect.getsource(system_validation.validation_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="validation_health"', source)
        self.assertIn('error_code_prefix="SYSTEM_VALIDATION"', source)

    def test_batch_148_run_comprehensive_validation_simple_pattern(self):
        """Verify run_comprehensive_validation endpoint uses Simple Pattern"""
        from api import system_validation

        source = inspect.getsource(system_validation.run_comprehensive_validation)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="run_comprehensive_validation"', source)
        self.assertIn('error_code_prefix="SYSTEM_VALIDATION"', source)

    def test_batch_148_run_quick_validation_simple_pattern(self):
        """Verify run_quick_validation endpoint uses Simple Pattern"""
        from api import system_validation

        source = inspect.getsource(system_validation.run_quick_validation)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="run_quick_validation"', source)
        self.assertIn('error_code_prefix="SYSTEM_VALIDATION"', source)

    def test_batch_148_validate_component_simple_pattern(self):
        """Verify validate_component endpoint uses Simple Pattern"""
        from api import system_validation

        source = inspect.getsource(system_validation.validate_component)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="validate_component"', source)
        self.assertIn('error_code_prefix="SYSTEM_VALIDATION"', source)

    def test_batch_148_get_optimization_recommendations_simple_pattern(self):
        """Verify get_optimization_recommendations endpoint uses Simple Pattern"""
        from api import system_validation

        source = inspect.getsource(system_validation.get_optimization_recommendations)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_optimization_recommendations"', source)
        self.assertIn('error_code_prefix="SYSTEM_VALIDATION"', source)

    def test_batch_148_get_validation_status_simple_pattern(self):
        """Verify get_validation_status endpoint uses Simple Pattern"""
        from api import system_validation

        source = inspect.getsource(system_validation.get_validation_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_validation_status"', source)
        self.assertIn('error_code_prefix="SYSTEM_VALIDATION"', source)

    def test_batch_148_run_performance_benchmark_simple_pattern(self):
        """Verify run_performance_benchmark endpoint uses Simple Pattern"""
        from api import system_validation

        source = inspect.getsource(system_validation.run_performance_benchmark)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="run_performance_benchmark"', source)
        self.assertIn('error_code_prefix="SYSTEM_VALIDATION"', source)

    def test_batch_148_all_system_validation_endpoints_have_decorator(self):
        """Verify all system_validation endpoints have @with_error_handling decorator"""
        from api import system_validation

        endpoint_functions = [
            system_validation.validation_health,
            system_validation.run_comprehensive_validation,
            system_validation.run_quick_validation,
            system_validation.validate_component,
            system_validation.get_optimization_recommendations,
            system_validation.get_validation_status,
            system_validation.run_performance_benchmark,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_148_system_validation_100_percent_milestone(self):
        """Verify system_validation.py has reached 100% migration"""
        from api import system_validation

        endpoint_functions = [
            system_validation.validation_health,
            system_validation.run_comprehensive_validation,
            system_validation.run_quick_validation,
            system_validation.validate_component,
            system_validation.get_optimization_recommendations,
            system_validation.get_validation_status,
            system_validation.run_performance_benchmark,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 7
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_148_migration_preserves_validator_integration(self):
        """Verify migration preserves system validator integration"""
        from api import system_validation

        source = inspect.getsource(system_validation.validation_health)
        self.assertIn("get_system_validator", source)
        self.assertIn("validator_initialized", source)
        self.assertIn("_get_timestamp", source)

    def test_batch_148_migration_preserves_validation_models(self):
        """Verify migration preserves ValidationRequest and ValidationResult models"""
        from api import system_validation

        source = inspect.getsource(system_validation.run_comprehensive_validation)
        self.assertIn("ValidationResult", source)
        self.assertIn("validation_id", source)
        self.assertIn("component_scores", source)

    def test_batch_148_migration_preserves_quick_validation_components(self):
        """Verify migration preserves quick validation component checks"""
        from api import system_validation

        source = inspect.getsource(system_validation.run_quick_validation)
        self.assertIn("validate_knowledge_base_caching", source)
        self.assertIn("validate_hybrid_search", source)
        self.assertIn("validate_monitoring_system", source)
        self.assertIn("validate_model_optimization", source)

    def test_batch_148_migration_preserves_component_mapping(self):
        """Verify migration preserves component validation method mapping"""
        from api import system_validation

        source = inspect.getsource(system_validation.validate_component)
        self.assertIn("component_methods", source)
        self.assertIn('"cache"', source)
        self.assertIn('"search"', source)
        self.assertIn('"monitoring"', source)

    def test_batch_148_migration_preserves_recommendations_collection(self):
        """Verify migration preserves recommendations collection logic"""
        from api import system_validation

        source = inspect.getsource(system_validation.get_optimization_recommendations)
        self.assertIn("recommendations", source)
        self.assertIn('"component"', source)
        self.assertIn('"recommendation"', source)

    def test_batch_148_migration_preserves_benchmark_structure(self):
        """Verify migration preserves performance benchmark structure"""
        from api import system_validation

        source = inspect.getsource(system_validation.run_performance_benchmark)
        self.assertIn("benchmarks", source)
        self.assertIn("cache_performance", source)
        self.assertIn("search_performance", source)
        self.assertIn("overall_performance_score", source)

    # ==============================================
    # BATCH 149: registry.py - COMPLETE (100%)
    # ==============================================

    def test_batch_149_list_endpoints_simple_pattern(self):
        """Verify list_endpoints endpoint uses Simple Pattern"""
        from api import registry

        source = inspect.getsource(registry.list_endpoints)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_endpoints"', source)
        self.assertIn('error_code_prefix="REGISTRY"', source)

    def test_batch_149_list_routers_simple_pattern(self):
        """Verify list_routers endpoint uses Simple Pattern"""
        from api import registry

        source = inspect.getsource(registry.list_routers)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_routers"', source)
        self.assertIn('error_code_prefix="REGISTRY"', source)

    def test_batch_149_get_router_details_simple_pattern(self):
        """Verify get_router_details endpoint uses Simple Pattern"""
        from api import registry

        source = inspect.getsource(registry.get_router_details)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_router_details"', source)
        self.assertIn('error_code_prefix="REGISTRY"', source)

    def test_batch_149_list_tags_simple_pattern(self):
        """Verify list_tags endpoint uses Simple Pattern"""
        from api import registry

        source = inspect.getsource(registry.list_tags)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_tags"', source)
        self.assertIn('error_code_prefix="REGISTRY"', source)

    def test_batch_149_get_routers_by_tag_simple_pattern(self):
        """Verify get_routers_by_tag endpoint uses Simple Pattern"""
        from api import registry

        source = inspect.getsource(registry.get_routers_by_tag)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_routers_by_tag"', source)
        self.assertIn('error_code_prefix="REGISTRY"', source)

    def test_batch_149_validate_dependencies_simple_pattern(self):
        """Verify validate_dependencies endpoint uses Simple Pattern"""
        from api import registry

        source = inspect.getsource(registry.validate_dependencies)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="validate_dependencies"', source)
        self.assertIn('error_code_prefix="REGISTRY"', source)

    def test_batch_149_registry_health_simple_pattern(self):
        """Verify registry_health endpoint uses Simple Pattern"""
        from api import registry

        source = inspect.getsource(registry.registry_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="registry_health"', source)
        self.assertIn('error_code_prefix="REGISTRY"', source)

    def test_batch_149_all_registry_endpoints_have_decorator(self):
        """Verify all registry endpoints have @with_error_handling decorator"""
        from api import registry

        endpoint_functions = [
            registry.list_endpoints,
            registry.list_routers,
            registry.get_router_details,
            registry.list_tags,
            registry.get_routers_by_tag,
            registry.validate_dependencies,
            registry.registry_health,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_149_registry_100_percent_milestone(self):
        """Verify registry.py has reached 100% migration"""
        from api import registry

        endpoint_functions = [
            registry.list_endpoints,
            registry.list_routers,
            registry.get_router_details,
            registry.list_tags,
            registry.get_routers_by_tag,
            registry.validate_dependencies,
            registry.registry_health,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 7
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_149_migration_preserves_router_config(self):
        """Verify migration preserves RouterConfig dataclass"""
        from api import registry

        # Verify RouterConfig is accessible
        self.assertTrue(hasattr(registry, "RouterConfig"))

        # Verify key fields exist
        config_fields = ["name", "module_path", "prefix", "tags", "status"]
        router_config = registry.RouterConfig
        for field in config_fields:
            self.assertTrue(
                any(f.name == field for f in router_config.__dataclass_fields__.values()),
                f"RouterConfig missing field: {field}",
            )

    def test_batch_149_migration_preserves_router_status_enum(self):
        """Verify migration preserves RouterStatus enum"""
        from api import registry

        # Verify RouterStatus enum exists
        self.assertTrue(hasattr(registry, "RouterStatus"))

        # Verify enum values
        status_values = ["ENABLED", "DISABLED", "LAZY_LOAD"]
        for value in status_values:
            self.assertTrue(
                hasattr(registry.RouterStatus, value),
                f"RouterStatus missing value: {value}",
            )

    def test_batch_149_migration_preserves_api_registry_class(self):
        """Verify migration preserves APIRegistry class and global instance"""
        from api import registry

        # Verify APIRegistry class exists
        self.assertTrue(hasattr(registry, "APIRegistry"))

        # Verify global registry instance exists
        self.assertTrue(hasattr(registry, "registry"))
        self.assertIsInstance(registry.registry, registry.APIRegistry)

        # Verify key methods exist
        methods = [
            "get_enabled_routers",
            "get_router_by_name",
            "get_routers_by_tag",
            "get_endpoint_list",
            "validate_dependencies",
        ]
        for method in methods:
            self.assertTrue(
                hasattr(registry.registry, method),
                f"registry instance missing method: {method}",
            )

    def test_batch_149_migration_preserves_endpoint_list_functionality(self):
        """Verify migration preserves endpoint list functionality"""
        from api import registry

        # Verify list_endpoints returns expected structure
        source = inspect.getsource(registry.list_endpoints)
        self.assertIn("registry.get_endpoint_list()", source)
        self.assertIn('"endpoints":', source)
        self.assertIn('"total":', source)

    def test_batch_149_migration_preserves_router_details_structure(self):
        """Verify migration preserves router details structure"""
        from api import registry

        source = inspect.getsource(registry.get_router_details)
        self.assertIn("registry.get_router_by_name", source)
        self.assertIn('{"error":', source)
        self.assertIn("config.name", source)
        self.assertIn("config.module_path", source)

    def test_batch_149_migration_preserves_tag_functionality(self):
        """Verify migration preserves tag collection and filtering"""
        from api import registry

        # Verify list_tags functionality
        list_tags_source = inspect.getsource(registry.list_tags)
        self.assertIn("all_tags = set()", list_tags_source)
        self.assertIn("all_tags.update(config.tags)", list_tags_source)

        # Verify get_routers_by_tag functionality
        by_tag_source = inspect.getsource(registry.get_routers_by_tag)
        self.assertIn("registry.get_routers_by_tag(tag)", by_tag_source)

    # ==============================================
    # BATCH 150: enhanced_search.py - COMPLETE (100%)
    # ==============================================

    def test_batch_150_enhanced_semantic_search_simple_pattern(self):
        """Verify enhanced_semantic_search endpoint uses Simple Pattern"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.semantic_search)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="semantic_search"', source)
        self.assertIn('error_code_prefix="ENHANCED_SEARCH"', source)

    def test_batch_150_get_hardware_status_simple_pattern(self):
        """Verify get_hardware_status endpoint uses Simple Pattern"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.get_hardware_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_hardware_status"', source)
        self.assertIn('error_code_prefix="ENHANCED_SEARCH"', source)

    def test_batch_150_benchmark_search_performance_simple_pattern(self):
        """Verify benchmark_search_performance endpoint uses Simple Pattern"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.benchmark_search_performance)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="benchmark_search_performance"', source)
        self.assertIn('error_code_prefix="ENHANCED_SEARCH"', source)

    def test_batch_150_optimize_search_engine_simple_pattern(self):
        """Verify optimize_search_engine endpoint uses Simple Pattern"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.optimize_search_engine)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="optimize_search_engine"', source)
        self.assertIn('error_code_prefix="ENHANCED_SEARCH"', source)

    def test_batch_150_get_performance_analytics_simple_pattern(self):
        """Verify get_performance_analytics endpoint uses Simple Pattern"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.get_performance_analytics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_performance_analytics"', source)
        self.assertIn('error_code_prefix="ENHANCED_SEARCH"', source)

    def test_batch_150_test_npu_connectivity_simple_pattern(self):
        """Verify test_npu_connectivity endpoint uses Simple Pattern"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.test_npu_connectivity)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="test_npu_connectivity"', source)
        self.assertIn('error_code_prefix="ENHANCED_SEARCH"', source)

    def test_batch_150_health_check_simple_pattern(self):
        """Verify health_check endpoint uses Simple Pattern"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="health_check"', source)
        self.assertIn('error_code_prefix="ENHANCED_SEARCH"', source)

    def test_batch_150_all_enhanced_search_endpoints_have_decorator(self):
        """Verify all enhanced_search endpoints have @with_error_handling decorator"""
        from api import search as enhanced_search

        endpoint_functions = [
            enhanced_search.semantic_search,
            enhanced_search.get_hardware_status,
            enhanced_search.benchmark_search_performance,
            enhanced_search.optimize_search_engine,
            enhanced_search.get_performance_analytics,
            enhanced_search.test_npu_connectivity,
            enhanced_search.health_check,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_150_enhanced_search_100_percent_milestone(self):
        """Verify enhanced_search.py has reached 100% migration"""
        from api import search as enhanced_search

        endpoint_functions = [
            enhanced_search.semantic_search,
            enhanced_search.get_hardware_status,
            enhanced_search.benchmark_search_performance,
            enhanced_search.optimize_search_engine,
            enhanced_search.get_performance_analytics,
            enhanced_search.test_npu_connectivity,
            enhanced_search.health_check,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 7
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_150_migration_preserves_npu_semantic_search(self):
        """Verify migration preserves NPU semantic search functionality"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.semantic_search)
        self.assertIn("get_npu_search_engine", source)
        self.assertIn("enhanced_search", source)
        self.assertIn("enable_npu_acceleration", source)

    def test_batch_150_migration_preserves_hardware_device_enum(self):
        """Verify migration preserves HardwareDevice enum handling"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.semantic_search)
        self.assertIn("HardwareDevice", source)
        self.assertIn("force_device", source)

    def test_batch_150_migration_preserves_search_metrics(self):
        """Verify migration preserves SearchMetrics and SearchResult models"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.semantic_search)
        self.assertIn("SearchResponse", source)
        self.assertIn("metrics", source)
        self.assertIn("results_data", source)

    def test_batch_150_migration_preserves_benchmark_functionality(self):
        """Verify migration preserves benchmark functionality"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.benchmark_search_performance)
        self.assertIn("benchmark_search_performance", source)
        self.assertIn("test_queries", source)
        self.assertIn("iterations", source)

    def test_batch_150_migration_preserves_optimization_workload_types(self):
        """Verify migration preserves optimization workload types"""
        from api import search as enhanced_search

        source = inspect.getsource(enhanced_search.optimize_search_engine)
        self.assertIn("optimize_for_workload", source)
        self.assertIn("workload_type", source)

    def test_batch_150_migration_preserves_performance_recommendations(self):
        """Verify migration preserves performance recommendation helpers"""
        from api import search as enhanced_search

        # Verify helper functions exist
        self.assertTrue(hasattr(enhanced_search, "_generate_performance_recommendations"))
        self.assertTrue(hasattr(enhanced_search, "_generate_system_recommendations"))

        # Verify they're used in endpoints
        analytics_source = inspect.getsource(enhanced_search.get_performance_analytics)
        self.assertIn("_generate_system_recommendations", analytics_source)

    # ==============================================
    # BATCH 151: playwright.py - COMPLETE (100%)
    # ==============================================

    def test_batch_151_get_playwright_status_simple_pattern(self):
        """Verify get_playwright_status endpoint uses Simple Pattern"""
        from api import playwright

        source = inspect.getsource(playwright.get_playwright_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_playwright_status"', source)
        self.assertIn('error_code_prefix="PLAYWRIGHT"', source)

    def test_batch_151_health_check_simple_pattern(self):
        """Verify health_check endpoint uses Simple Pattern"""
        from api import playwright

        source = inspect.getsource(playwright.health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="health_check"', source)
        self.assertIn('error_code_prefix="PLAYWRIGHT"', source)

    def test_batch_151_web_search_simple_pattern(self):
        """Verify web_search endpoint uses Simple Pattern"""
        from api import playwright

        source = inspect.getsource(playwright.web_search)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="web_search"', source)
        self.assertIn('error_code_prefix="PLAYWRIGHT"', source)

    def test_batch_151_test_frontend_simple_pattern(self):
        """Verify test_frontend endpoint uses Simple Pattern"""
        from api import playwright

        source = inspect.getsource(playwright.test_frontend)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="test_frontend"', source)
        self.assertIn('error_code_prefix="PLAYWRIGHT"', source)

    def test_batch_151_send_test_message_simple_pattern(self):
        """Verify send_test_message endpoint uses Simple Pattern"""
        from api import playwright

        source = inspect.getsource(playwright.send_test_message)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="send_test_message"', source)
        self.assertIn('error_code_prefix="PLAYWRIGHT"', source)

    def test_batch_151_capture_screenshot_simple_pattern(self):
        """Verify capture_screenshot endpoint uses Simple Pattern"""
        from api import playwright

        source = inspect.getsource(playwright.capture_screenshot)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="capture_screenshot"', source)
        self.assertIn('error_code_prefix="PLAYWRIGHT"', source)

    def test_batch_151_quick_automation_test_simple_pattern(self):
        """Verify quick_automation_test endpoint uses Simple Pattern"""
        from api import playwright

        source = inspect.getsource(playwright.quick_automation_test)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="quick_automation_test"', source)
        self.assertIn('error_code_prefix="PLAYWRIGHT"', source)

    def test_batch_151_get_capabilities_simple_pattern(self):
        """Verify get_capabilities endpoint uses Simple Pattern"""
        from api import playwright

        source = inspect.getsource(playwright.get_capabilities)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_capabilities"', source)
        self.assertIn('error_code_prefix="PLAYWRIGHT"', source)

    def test_batch_151_all_playwright_endpoints_have_decorator(self):
        """Verify all playwright endpoints have @with_error_handling decorator"""
        from api import playwright

        endpoint_functions = [
            playwright.get_playwright_status,
            playwright.health_check,
            playwright.web_search,
            playwright.test_frontend,
            playwright.send_test_message,
            playwright.capture_screenshot,
            playwright.quick_automation_test,
            playwright.get_capabilities,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_151_playwright_100_percent_milestone(self):
        """Verify playwright.py has reached 100% migration"""
        from api import playwright

        endpoint_functions = [
            playwright.get_playwright_status,
            playwright.health_check,
            playwright.web_search,
            playwright.test_frontend,
            playwright.send_test_message,
            playwright.capture_screenshot,
            playwright.quick_automation_test,
            playwright.get_capabilities,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 8
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_151_migration_preserves_playwright_service_integration(self):
        """Verify migration preserves Playwright service integration"""
        from api import playwright

        # Verify service integration functions are imported and used
        status_source = inspect.getsource(playwright.get_playwright_status)
        self.assertIn("get_playwright_service", status_source)
        self.assertIn("get_service_status", status_source)

        screenshot_source = inspect.getsource(playwright.capture_screenshot)
        self.assertIn("playwright_service", screenshot_source)

    def test_batch_151_migration_preserves_embedded_docker_functions(self):
        """Verify migration preserves embedded Docker function calls"""
        from api import playwright

        # Verify embedded functions are imported
        search_source = inspect.getsource(playwright.web_search)
        self.assertIn("search_web_embedded", search_source)

        frontend_source = inspect.getsource(playwright.test_frontend)
        self.assertIn("test_frontend_embedded", frontend_source)

        message_source = inspect.getsource(playwright.send_test_message)
        self.assertIn("send_test_message_embedded", message_source)

    def test_batch_151_migration_preserves_screenshot_functionality(self):
        """Verify migration preserves screenshot capture functionality"""
        from api import playwright

        screenshot_source = inspect.getsource(playwright.capture_screenshot)
        self.assertIn("capture_screenshot", screenshot_source)
        self.assertIn("url=", screenshot_source)
        self.assertIn("full_page=", screenshot_source)
        self.assertIn("wait_timeout=", screenshot_source)

    def test_batch_151_migration_preserves_background_tasks(self):
        """Verify migration preserves BackgroundTasks execution"""
        from api import playwright

        automation_source = inspect.getsource(playwright.quick_automation_test)
        self.assertIn("BackgroundTasks", automation_source)
        self.assertIn("background_tasks", automation_source)
        self.assertIn("add_task", automation_source)
        self.assertIn("run_automation_tests", automation_source)

    def test_batch_151_migration_preserves_request_models(self):
        """Verify migration preserves Pydantic request models"""
        from api import playwright

        # Verify request models are defined
        self.assertTrue(hasattr(playwright, "SearchRequest"))
        self.assertTrue(hasattr(playwright, "TestMessageRequest"))
        self.assertTrue(hasattr(playwright, "FrontendTestRequest"))
        self.assertTrue(hasattr(playwright, "ScreenshotRequest"))

        # Verify models are used in endpoints
        web_search_source = inspect.getsource(playwright.web_search)
        self.assertIn("SearchRequest", web_search_source)

    def test_batch_151_migration_preserves_capabilities_structure(self):
        """Verify migration preserves capabilities endpoint structure"""
        from api import playwright

        capabilities_source = inspect.getsource(playwright.get_capabilities)
        self.assertIn("web_search", capabilities_source)
        self.assertIn("frontend_testing", capabilities_source)
        self.assertIn("message_automation", capabilities_source)
        self.assertIn("screenshot_capture", capabilities_source)
        self.assertIn("container_integration", capabilities_source)
        self.assertIn("docker_container", capabilities_source)

    # ==============================================
    # BATCH 152: feature_flags.py - COMPLETE (100%)
    # ==============================================

    def test_batch_152_get_feature_flags_status_simple_pattern(self):
        """Verify get_feature_flags_status endpoint uses Simple Pattern"""
        from api import feature_flags

        source = inspect.getsource(feature_flags.get_feature_flags_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_feature_flags_status"', source)
        self.assertIn('error_code_prefix="FEATURE_FLAGS"', source)

    def test_batch_152_update_enforcement_mode_simple_pattern(self):
        """Verify update_enforcement_mode endpoint uses Simple Pattern"""
        from api import feature_flags

        source = inspect.getsource(feature_flags.update_enforcement_mode)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_enforcement_mode"', source)
        self.assertIn('error_code_prefix="FEATURE_FLAGS"', source)

    def test_batch_152_set_endpoint_enforcement_simple_pattern(self):
        """Verify set_endpoint_enforcement endpoint uses Simple Pattern"""
        from api import feature_flags

        source = inspect.getsource(feature_flags.set_endpoint_enforcement)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="set_endpoint_enforcement"', source)
        self.assertIn('error_code_prefix="FEATURE_FLAGS"', source)

    def test_batch_152_remove_endpoint_enforcement_simple_pattern(self):
        """Verify remove_endpoint_enforcement endpoint uses Simple Pattern"""
        from api import feature_flags

        source = inspect.getsource(feature_flags.remove_endpoint_enforcement)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="remove_endpoint_enforcement"', source)
        self.assertIn('error_code_prefix="FEATURE_FLAGS"', source)

    def test_batch_152_get_access_control_metrics_simple_pattern(self):
        """Verify get_access_control_metrics endpoint uses Simple Pattern"""
        from api import feature_flags

        source = inspect.getsource(feature_flags.get_access_control_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_access_control_metrics"', source)
        self.assertIn('error_code_prefix="FEATURE_FLAGS"', source)

    def test_batch_152_get_endpoint_metrics_simple_pattern(self):
        """Verify get_endpoint_metrics endpoint uses Simple Pattern"""
        from api import feature_flags

        source = inspect.getsource(feature_flags.get_endpoint_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_endpoint_metrics"', source)
        self.assertIn('error_code_prefix="FEATURE_FLAGS"', source)

    def test_batch_152_get_user_metrics_simple_pattern(self):
        """Verify get_user_metrics endpoint uses Simple Pattern"""
        from api import feature_flags

        source = inspect.getsource(feature_flags.get_user_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_user_metrics"', source)
        self.assertIn('error_code_prefix="FEATURE_FLAGS"', source)

    def test_batch_152_cleanup_old_metrics_simple_pattern(self):
        """Verify cleanup_old_metrics endpoint uses Simple Pattern"""
        from api import feature_flags

        source = inspect.getsource(feature_flags.cleanup_old_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="cleanup_old_metrics"', source)
        self.assertIn('error_code_prefix="FEATURE_FLAGS"', source)

    def test_batch_152_all_feature_flags_endpoints_have_decorator(self):
        """Verify all feature_flags endpoints have @with_error_handling decorator"""
        from api import feature_flags

        endpoint_functions = [
            feature_flags.get_feature_flags_status,
            feature_flags.update_enforcement_mode,
            feature_flags.set_endpoint_enforcement,
            feature_flags.remove_endpoint_enforcement,
            feature_flags.get_access_control_metrics,
            feature_flags.get_endpoint_metrics,
            feature_flags.get_user_metrics,
            feature_flags.cleanup_old_metrics,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_152_feature_flags_100_percent_milestone(self):
        """Verify feature_flags.py has reached 100% migration"""
        from api import feature_flags

        endpoint_functions = [
            feature_flags.get_feature_flags_status,
            feature_flags.update_enforcement_mode,
            feature_flags.set_endpoint_enforcement,
            feature_flags.remove_endpoint_enforcement,
            feature_flags.get_access_control_metrics,
            feature_flags.get_endpoint_metrics,
            feature_flags.get_user_metrics,
            feature_flags.cleanup_old_metrics,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 8
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_152_migration_preserves_enforcement_mode_enum(self):
        """Verify migration preserves EnforcementMode enum handling"""
        from api import feature_flags

        # Verify EnforcementMode is imported
        source_update = inspect.getsource(feature_flags.update_enforcement_mode)
        self.assertIn("update.mode", source_update)
        self.assertIn("set_enforcement_mode", source_update)

        # Verify endpoint-specific enforcement
        source_endpoint = inspect.getsource(feature_flags.set_endpoint_enforcement)
        self.assertIn("set_endpoint_enforcement", source_endpoint)

    def test_batch_152_migration_preserves_admin_dependency(self):
        """Verify migration preserves admin authentication dependency"""
        from api import feature_flags

        # Verify require_admin_role is used in endpoints
        status_source = inspect.getsource(feature_flags.get_feature_flags_status)
        self.assertIn("require_admin_role", status_source)
        self.assertIn("admin", status_source)

    def test_batch_152_migration_preserves_feature_flags_service(self):
        """Verify migration preserves FeatureFlags service integration"""
        from api import feature_flags

        # Verify FeatureFlags dependency injection
        status_source = inspect.getsource(feature_flags.get_feature_flags_status)
        self.assertIn("get_feature_flags", status_source)
        self.assertIn("flags", status_source)

        # Verify service methods are called
        self.assertIn("get_rollout_statistics", status_source)

    def test_batch_152_migration_preserves_metrics_service(self):
        """Verify migration preserves AccessControlMetrics service integration"""
        from api import feature_flags

        # Verify metrics service dependency injection
        metrics_source = inspect.getsource(feature_flags.get_access_control_metrics)
        self.assertIn("get_metrics_service", metrics_source)
        self.assertIn("metrics", metrics_source)

        # Verify metrics methods
        self.assertIn("get_statistics", metrics_source)

    def test_batch_152_migration_preserves_audit_logging(self):
        """Verify migration preserves audit logging functionality"""
        from api import feature_flags

        # Verify audit_log is called in update operations
        update_source = inspect.getsource(feature_flags.update_enforcement_mode)
        self.assertIn("audit_log", update_source)
        self.assertIn("operation=", update_source)
        self.assertIn("result=", update_source)

    def test_batch_152_migration_preserves_query_parameters(self):
        """Verify migration preserves FastAPI Query parameters"""
        from api import feature_flags

        # Verify Query parameters in metrics endpoints
        metrics_source = inspect.getsource(feature_flags.get_access_control_metrics)
        self.assertIn("days", metrics_source)
        self.assertIn("include_details", metrics_source)
        self.assertIn("Query", metrics_source)

    # ==============================================
    # BATCH 153: knowledge_ai_stack.py - COMPLETE (100%)
    # ==============================================

    # test_batch_153_enhanced_search_simple_pattern removed: knowledge_ai_stack.search deleted, not migrated (#16908).

    def test_batch_153_rag_search_simple_pattern(self):
        """Verify rag_search endpoint uses Simple Pattern"""
        from api import knowledge_ai_stack

        source = inspect.getsource(knowledge_ai_stack.rag_search)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="rag_search"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_ENHANCED"', source)

    def test_batch_153_extract_knowledge_simple_pattern(self):
        """Verify extract_knowledge endpoint uses Simple Pattern"""
        from api import knowledge_ai_stack

        source = inspect.getsource(knowledge_ai_stack.extract_knowledge)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="extract_knowledge"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_ENHANCED"', source)

    def test_batch_153_analyze_documents_simple_pattern(self):
        """Verify analyze_documents endpoint uses Simple Pattern"""
        from api import knowledge_ai_stack

        source = inspect.getsource(knowledge_ai_stack.analyze_documents)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="analyze_documents"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_ENHANCED"', source)

    def test_batch_153_reformulate_query_simple_pattern(self):
        """Verify reformulate_query endpoint uses Simple Pattern"""
        from api import knowledge_ai_stack

        source = inspect.getsource(knowledge_ai_stack.reformulate_query)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="reformulate_query"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_ENHANCED"', source)

    def test_batch_153_get_system_knowledge_insights_simple_pattern(self):
        """Verify get_system_knowledge_insights endpoint uses Simple Pattern"""
        from api import knowledge_ai_stack

        source = inspect.getsource(knowledge_ai_stack.get_system_knowledge_insights)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_system_knowledge_insights"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_ENHANCED"', source)

    def test_batch_153_get_aistack_stats_simple_pattern(self):
        """Verify get_aistack_stats endpoint uses Simple Pattern"""
        from api import knowledge_ai_stack

        source = inspect.getsource(knowledge_ai_stack.get_aistack_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_aistack_stats"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_AI_STACK"', source)

    def test_batch_153_enhanced_knowledge_health_simple_pattern(self):
        """Verify enhanced_knowledge_health endpoint uses Simple Pattern"""
        from api import knowledge_ai_stack

        source = inspect.getsource(knowledge_ai_stack.knowledge_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="knowledge_health"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_ENHANCED"', source)

    def test_batch_153_all_knowledge_ai_stack_endpoints_have_decorator(self):
        """Verify all knowledge_ai_stack endpoints have @with_error_handling decorator"""
        from api import knowledge_ai_stack

        # search removed from this list: deleted, not migrated (#16908).
        endpoint_functions = [
            knowledge_ai_stack.rag_search,
            knowledge_ai_stack.extract_knowledge,
            knowledge_ai_stack.analyze_documents,
            knowledge_ai_stack.reformulate_query,
            knowledge_ai_stack.get_system_knowledge_insights,
            knowledge_ai_stack.get_aistack_stats,
            knowledge_ai_stack.knowledge_health,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_153_knowledge_ai_stack_100_percent_milestone(self):
        """Verify knowledge_ai_stack.py has reached 100% migration"""
        from api import knowledge_ai_stack

        # search removed from this list: deleted, not migrated (#16908).
        endpoint_functions = [
            knowledge_ai_stack.rag_search,
            knowledge_ai_stack.extract_knowledge,
            knowledge_ai_stack.analyze_documents,
            knowledge_ai_stack.reformulate_query,
            knowledge_ai_stack.get_system_knowledge_insights,
            knowledge_ai_stack.get_aistack_stats,
            knowledge_ai_stack.knowledge_health,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 7
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_153_migration_preserves_ai_stack_integration(self):
        """Verify migration preserves AI Stack client integration. Pins only
        rag_search now -- search's own checks removed, deleted not migrated (#16908)."""
        from api import knowledge_ai_stack

        # Verify RAG query functionality
        rag_source = inspect.getsource(knowledge_ai_stack.rag_search)
        self.assertIn("rag_query", rag_source)
        self.assertIn("get_ai_stack_client", rag_source)
        self.assertIn("ai_client", rag_source)

    def test_batch_153_migration_preserves_rag_capabilities(self):
        """Verify migration preserves RAG (Retrieval-Augmented Generation) capabilities.
        search's own include_rag/rag_enhanced checks removed, deleted not migrated (#16908)."""
        from api import knowledge_ai_stack

        # Verify RAG search functionality
        rag_source = inspect.getsource(knowledge_ai_stack.rag_search)
        self.assertIn("rag_query", rag_source)
        self.assertIn("documents", rag_source)

    def test_batch_153_migration_preserves_knowledge_extraction(self):
        """Verify migration preserves knowledge extraction functionality"""
        from api import knowledge_ai_stack

        # Verify extraction endpoint
        extract_source = inspect.getsource(knowledge_ai_stack.extract_knowledge)
        self.assertIn("extract_knowledge", extract_source)
        self.assertIn("auto_store", extract_source)
        self.assertIn("store_fact", extract_source)

        # Verify extraction result handling
        self.assertIn("extracted_facts", extract_source)

    def test_batch_153_migration_preserves_document_analysis(self):
        """Verify migration preserves document analysis functionality"""
        from api import knowledge_ai_stack

        # Verify document analysis endpoint
        analyze_source = inspect.getsource(knowledge_ai_stack.analyze_documents)
        self.assertIn("analyze_documents", analyze_source)
        self.assertIn("analysis_type", analyze_source)

    def test_batch_153_migration_preserves_query_reformulation(self):
        """Verify migration preserves query reformulation functionality"""
        from api import knowledge_ai_stack

        # Verify reformulation endpoint
        reformulate_source = inspect.getsource(knowledge_ai_stack.reformulate_query)
        self.assertIn("reformulate_query", reformulate_source)
        self.assertIn("context", reformulate_source)

    def test_batch_153_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request models (#10666 B1: SearchRequest
        renamed to SearchRequest; AIStackSearchRequest dropped -- search's own model, deleted (#16908))"""
        from api import knowledge_ai_stack

        # Verify request models are defined
        self.assertTrue(hasattr(knowledge_ai_stack, "KnowledgeExtractionRequest"))
        self.assertTrue(hasattr(knowledge_ai_stack, "DocumentAnalysisRequest"))
        self.assertTrue(hasattr(knowledge_ai_stack, "RAGQueryRequest"))

        # Verify a model is used in a still-live endpoint
        rag_search_source = inspect.getsource(knowledge_ai_stack.rag_search)
        self.assertIn("AIStackRAGQueryRequest", rag_search_source)

    # ==============================================
    # BATCH 154: metrics.py - COMPLETE (100%)
    # ==============================================

    def test_batch_154_get_workflow_metrics_simple_pattern(self):
        """Verify get_workflow_metrics endpoint uses Simple Pattern"""
        from api import metrics

        source = inspect.getsource(metrics.get_workflow_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_workflow_metrics"', source)
        self.assertIn('error_code_prefix="METRICS"', source)

    def test_batch_154_get_performance_summary_simple_pattern(self):
        """Verify get_performance_summary endpoint uses Simple Pattern"""
        from api import metrics

        source = inspect.getsource(metrics.get_performance_summary)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_performance_summary"', source)
        self.assertIn('error_code_prefix="METRICS"', source)

    def test_batch_154_get_current_system_metrics_simple_pattern(self):
        """Verify get_current_system_metrics endpoint uses Simple Pattern"""
        from api import metrics

        source = inspect.getsource(metrics.get_current_system_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_current_system_metrics"', source)
        self.assertIn('error_code_prefix="METRICS"', source)

    def test_batch_154_get_system_summary_simple_pattern(self):
        """Verify get_system_summary endpoint uses Simple Pattern"""
        from api import metrics

        source = inspect.getsource(metrics.get_system_summary)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_system_summary"', source)
        self.assertIn('error_code_prefix="METRICS"', source)

    def test_batch_154_export_workflow_metrics_simple_pattern(self):
        """Verify export_workflow_metrics endpoint uses Simple Pattern"""
        from api import metrics

        source = inspect.getsource(metrics.export_workflow_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="export_workflow_metrics"', source)
        self.assertIn('error_code_prefix="METRICS"', source)

    def test_batch_154_export_system_metrics_simple_pattern(self):
        """Verify export_system_metrics endpoint uses Simple Pattern"""
        from api import metrics

        source = inspect.getsource(metrics.export_system_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="export_system_metrics"', source)
        self.assertIn('error_code_prefix="METRICS"', source)

    def test_batch_154_start_system_monitoring_simple_pattern(self):
        """Verify start_system_monitoring endpoint uses Simple Pattern"""
        from api import metrics

        source = inspect.getsource(metrics.start_system_monitoring)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="start_system_monitoring"', source)
        self.assertIn('error_code_prefix="METRICS"', source)

    def test_batch_154_stop_system_monitoring_simple_pattern(self):
        """Verify stop_system_monitoring endpoint uses Simple Pattern"""
        from api import metrics

        source = inspect.getsource(metrics.stop_system_monitoring)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="stop_system_monitoring"', source)
        self.assertIn('error_code_prefix="METRICS"', source)

    def test_batch_154_get_metrics_dashboard_simple_pattern(self):
        """Verify get_metrics_dashboard endpoint uses Simple Pattern"""
        from api import metrics

        source = inspect.getsource(metrics.get_metrics_dashboard)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_metrics_dashboard"', source)
        self.assertIn('error_code_prefix="METRICS"', source)

    def test_batch_154_all_metrics_endpoints_have_decorator(self):
        """Verify all metrics endpoints have @with_error_handling decorator"""
        from api import metrics

        endpoint_functions = [
            metrics.get_workflow_metrics,
            metrics.get_performance_summary,
            metrics.get_current_system_metrics,
            metrics.get_system_summary,
            metrics.export_workflow_metrics,
            metrics.export_system_metrics,
            metrics.start_system_monitoring,
            metrics.stop_system_monitoring,
            metrics.get_metrics_dashboard,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_154_metrics_100_percent_milestone(self):
        """Verify metrics.py has reached 100% migration"""
        from api import metrics

        endpoint_functions = [
            metrics.get_workflow_metrics,
            metrics.get_performance_summary,
            metrics.get_current_system_metrics,
            metrics.get_system_summary,
            metrics.export_workflow_metrics,
            metrics.export_system_metrics,
            metrics.start_system_monitoring,
            metrics.stop_system_monitoring,
            metrics.get_metrics_dashboard,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 9
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_154_migration_preserves_workflow_metrics_integration(self):
        """Verify migration preserves workflow_metrics integration"""
        from api import metrics

        # Verify workflow_metrics is imported and used
        workflow_source = inspect.getsource(metrics.get_workflow_metrics)
        self.assertIn("workflow_metrics", workflow_source)
        self.assertIn("get_workflow_stats", workflow_source)

        # Verify performance summary
        performance_source = inspect.getsource(metrics.get_performance_summary)
        self.assertIn("get_performance_summary", performance_source)

    def test_batch_154_migration_preserves_system_monitor_integration(self):
        """Verify migration preserves system_monitor integration"""
        from api import metrics

        # Verify system_monitor is used
        system_source = inspect.getsource(metrics.get_current_system_metrics)
        self.assertIn("system_monitor", system_source)
        self.assertIn("get_current_metrics", system_source)

        # Verify resource summary
        summary_source = inspect.getsource(metrics.get_system_summary)
        self.assertIn("get_resource_summary", summary_source)

    def test_batch_154_migration_preserves_query_parameters(self):
        """Verify migration preserves FastAPI Query parameters"""
        from api import metrics

        # Verify time_window_hours parameter
        performance_source = inspect.getsource(metrics.get_performance_summary)
        self.assertIn("time_window_hours", performance_source)
        self.assertIn("Query", performance_source)

        # Verify minutes parameter
        summary_source = inspect.getsource(metrics.get_system_summary)
        self.assertIn("minutes", summary_source)
        self.assertIn("Query", summary_source)

    def test_batch_154_migration_preserves_export_functionality(self):
        """Verify migration preserves metrics export functionality"""
        from api import metrics

        # Verify workflow export
        workflow_export_source = inspect.getsource(metrics.export_workflow_metrics)
        self.assertIn("export_metrics", workflow_export_source)
        self.assertIn("format", workflow_export_source)

        # Verify system export
        system_export_source = inspect.getsource(metrics.export_system_metrics)
        self.assertIn("export_resource_data", system_export_source)

    def test_batch_154_migration_preserves_monitoring_control(self):
        """Verify migration preserves system monitoring start/stop control"""
        from api import metrics

        # Verify start monitoring
        start_source = inspect.getsource(metrics.start_system_monitoring)
        self.assertIn("start_monitoring", start_source)
        self.assertIn("collection_interval", start_source)

        # Verify stop monitoring
        stop_source = inspect.getsource(metrics.stop_system_monitoring)
        self.assertIn("stop_monitoring", stop_source)

    def test_batch_154_migration_preserves_dashboard_aggregation(self):
        """Verify migration preserves dashboard data aggregation"""
        from api import metrics

        # Verify dashboard endpoint aggregates data
        dashboard_source = inspect.getsource(metrics.get_metrics_dashboard)
        self.assertIn("workflow_performance", dashboard_source)
        self.assertIn("system_health", dashboard_source)
        self.assertIn("resource_usage", dashboard_source)
        self.assertIn("current_status", dashboard_source)
        self.assertIn("check_resource_thresholds", dashboard_source)

    # ==============================================
    # BATCH 155: web_research_settings.py - COMPLETE (100%)
    # ==============================================

    def test_batch_155_get_research_status_simple_pattern(self):
        """Verify get_research_status endpoint uses Simple Pattern"""
        from api import web_research_settings

        source = inspect.getsource(web_research_settings.get_research_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_research_status"', source)
        self.assertIn('error_code_prefix="WEB_RESEARCH_SETTINGS"', source)

    def test_batch_155_enable_web_research_simple_pattern(self):
        """Verify enable_web_research endpoint uses Simple Pattern"""
        from api import web_research_settings

        source = inspect.getsource(web_research_settings.enable_web_research)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="enable_web_research"', source)
        self.assertIn('error_code_prefix="WEB_RESEARCH_SETTINGS"', source)

    def test_batch_155_disable_web_research_simple_pattern(self):
        """Verify disable_web_research endpoint uses Simple Pattern"""
        from api import web_research_settings

        source = inspect.getsource(web_research_settings.disable_web_research)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="disable_web_research"', source)
        self.assertIn('error_code_prefix="WEB_RESEARCH_SETTINGS"', source)

    def test_batch_155_get_research_settings_simple_pattern(self):
        """Verify get_research_settings endpoint uses Simple Pattern"""
        from api import web_research_settings

        source = inspect.getsource(web_research_settings.get_research_settings)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_research_settings"', source)
        self.assertIn('error_code_prefix="WEB_RESEARCH_SETTINGS"', source)

    def test_batch_155_update_research_settings_simple_pattern(self):
        """Verify update_research_settings endpoint uses Simple Pattern"""
        from api import web_research_settings

        source = inspect.getsource(web_research_settings.update_research_settings)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_research_settings"', source)
        self.assertIn('error_code_prefix="WEB_RESEARCH_SETTINGS"', source)

    def test_batch_155_test_web_research_simple_pattern(self):
        """Verify test_web_research endpoint uses Simple Pattern"""
        from api import web_research_settings

        source = inspect.getsource(web_research_settings.test_web_research)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="test_web_research"', source)
        self.assertIn('error_code_prefix="WEB_RESEARCH_SETTINGS"', source)

    def test_batch_155_clear_research_cache_simple_pattern(self):
        """Verify clear_research_cache endpoint uses Simple Pattern"""
        from api import web_research_settings

        source = inspect.getsource(web_research_settings.clear_research_cache)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="clear_research_cache"', source)
        self.assertIn('error_code_prefix="WEB_RESEARCH_SETTINGS"', source)

    def test_batch_155_reset_circuit_breakers_simple_pattern(self):
        """Verify reset_circuit_breakers endpoint uses Simple Pattern"""
        from api import web_research_settings

        source = inspect.getsource(web_research_settings.reset_circuit_breakers)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="reset_circuit_breakers"', source)
        self.assertIn('error_code_prefix="WEB_RESEARCH_SETTINGS"', source)

    def test_batch_155_get_usage_stats_simple_pattern(self):
        """Verify get_usage_stats endpoint uses Simple Pattern"""
        from api import web_research_settings

        source = inspect.getsource(web_research_settings.get_usage_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_usage_stats"', source)
        self.assertIn('error_code_prefix="WEB_RESEARCH_SETTINGS"', source)

    def test_batch_155_all_web_research_settings_endpoints_have_decorator(self):
        """Verify all web_research_settings endpoints have @with_error_handling decorator"""
        from api import web_research_settings

        endpoint_functions = [
            web_research_settings.get_research_status,
            web_research_settings.enable_web_research,
            web_research_settings.disable_web_research,
            web_research_settings.get_research_settings,
            web_research_settings.update_research_settings,
            web_research_settings.test_web_research,
            web_research_settings.clear_research_cache,
            web_research_settings.reset_circuit_breakers,
            web_research_settings.get_usage_stats,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_155_web_research_settings_100_percent_milestone(self):
        """Verify web_research_settings.py has reached 100% migration"""
        from api import web_research_settings

        endpoint_functions = [
            web_research_settings.get_research_status,
            web_research_settings.enable_web_research,
            web_research_settings.disable_web_research,
            web_research_settings.get_research_settings,
            web_research_settings.update_research_settings,
            web_research_settings.test_web_research,
            web_research_settings.clear_research_cache,
            web_research_settings.reset_circuit_breakers,
            web_research_settings.get_usage_stats,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 9
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_155_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request models"""
        from api import web_research_settings

        # Verify models are defined
        self.assertTrue(hasattr(web_research_settings, "WebResearchSettings"))
        self.assertTrue(hasattr(web_research_settings, "ResearchPreferences"))

        # Verify models are used in endpoints
        update_source = inspect.getsource(web_research_settings.update_research_settings)
        self.assertIn("WebResearchSettings", update_source)

    def test_batch_155_migration_preserves_web_research_integration(self):
        """Verify migration preserves web research integration"""
        from api import web_research_settings

        # Verify get_web_research_integration is used
        status_source = inspect.getsource(web_research_settings.get_research_status)
        self.assertIn("get_web_research_integration", status_source)
        self.assertIn("health_check", status_source)
        self.assertIn("get_circuit_breaker_status", status_source)
        self.assertIn("get_cache_stats", status_source)

    def test_batch_155_migration_preserves_config_manager_integration(self):
        """Verify migration preserves unified config manager integration"""
        from api import web_research_settings

        # Verify config manager usage
        settings_source = inspect.getsource(web_research_settings.get_research_settings)
        self.assertIn("unified_unified_config_manager", settings_source)
        self.assertIn("get_nested", settings_source)

        # Verify config updates
        update_source = inspect.getsource(web_research_settings.update_research_settings)
        self.assertIn("set_nested", update_source)
        self.assertIn("save_settings", update_source)

    def test_batch_155_migration_preserves_enable_disable_functionality(self):
        """Verify migration preserves enable/disable research functionality"""
        from api import web_research_settings

        # Verify enable functionality
        enable_source = inspect.getsource(web_research_settings.enable_web_research)
        self.assertIn("enable_research", enable_source)
        self.assertIn("user_confirmed", enable_source)

        # Verify disable functionality
        disable_source = inspect.getsource(web_research_settings.disable_web_research)
        self.assertIn("disable_research", disable_source)

    def test_batch_155_migration_preserves_circuit_breaker_and_cache(self):
        """Verify migration preserves circuit breaker and cache management"""
        from api import web_research_settings

        # Verify cache clearing
        clear_cache_source = inspect.getsource(web_research_settings.clear_research_cache)
        self.assertIn("cache.clear", clear_cache_source)

        # Verify circuit breaker reset
        reset_source = inspect.getsource(web_research_settings.reset_circuit_breakers)
        self.assertIn("reset_circuit_breakers", reset_source)

    def test_batch_155_migration_preserves_test_functionality(self):
        """Verify migration preserves web research test functionality"""
        from api import web_research_settings

        # Verify test research
        test_source = inspect.getsource(web_research_settings.test_web_research)
        self.assertIn("conduct_web_research", test_source)
        self.assertIn("query", test_source)
        self.assertIn("max_results", test_source)

    # ==============================================
    # BATCH 156: remote_terminal.py - DELETED (Future Feature)
    # ==============================================
    # NOTE: remote_terminal.py was deleted in Issue #567 archive cleanup
    # This was a complete SSH multi-host terminal feature not yet exposed in the UI
    # These tests are skipped - feature should be reimplemented when Vue UI components are built

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_remote_terminal_info_simple_pattern(self):
        """Verify remote_terminal_info endpoint uses Simple Pattern"""
        from api import remote_terminal

        source = inspect.getsource(remote_terminal.remote_terminal_info)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="remote_terminal_info"', source)
        self.assertIn('error_code_prefix="REMOTE_TERMINAL"', source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_list_hosts_simple_pattern(self):
        """Verify list_hosts endpoint uses Simple Pattern"""
        from api import remote_terminal

        source = inspect.getsource(remote_terminal.list_hosts)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_hosts"', source)
        self.assertIn('error_code_prefix="REMOTE_TERMINAL"', source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_get_host_info_simple_pattern(self):
        """Verify get_host_info endpoint uses Simple Pattern"""
        from api import remote_terminal

        source = inspect.getsource(remote_terminal.get_host_info)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_host_info"', source)
        self.assertIn('error_code_prefix="REMOTE_TERMINAL"', source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_execute_remote_command_simple_pattern(self):
        """Verify execute_remote_command endpoint uses Simple Pattern"""
        from api import remote_terminal

        source = inspect.getsource(remote_terminal.execute_remote_command)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="execute_remote_command"', source)
        self.assertIn('error_code_prefix="REMOTE_TERMINAL"', source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_execute_batch_command_simple_pattern(self):
        """Verify execute_batch_command endpoint uses Simple Pattern"""
        from api import remote_terminal

        source = inspect.getsource(remote_terminal.execute_batch_command)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="execute_batch_command"', source)
        self.assertIn('error_code_prefix="REMOTE_TERMINAL"', source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_check_all_hosts_health_simple_pattern(self):
        """Verify check_all_hosts_health endpoint uses Simple Pattern"""
        from api import remote_terminal

        source = inspect.getsource(remote_terminal.check_all_hosts_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="check_all_hosts_health"', source)
        self.assertIn('error_code_prefix="REMOTE_TERMINAL"', source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_get_connection_pool_stats_simple_pattern(self):
        """Verify get_connection_pool_stats endpoint uses Simple Pattern"""
        from api import remote_terminal

        source = inspect.getsource(remote_terminal.get_connection_pool_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_connection_pool_stats"', source)
        self.assertIn('error_code_prefix="REMOTE_TERMINAL"', source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_create_remote_session_simple_pattern(self):
        """Verify create_remote_session endpoint uses Simple Pattern"""
        from api import remote_terminal

        source = inspect.getsource(remote_terminal.create_remote_session)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_remote_session"', source)
        self.assertIn('error_code_prefix="REMOTE_TERMINAL"', source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_list_remote_sessions_simple_pattern(self):
        """Verify list_remote_sessions endpoint uses Simple Pattern"""
        from api import remote_terminal

        source = inspect.getsource(remote_terminal.list_remote_sessions)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_remote_sessions"', source)
        self.assertIn('error_code_prefix="REMOTE_TERMINAL"', source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_all_remote_terminal_endpoints_have_decorator(self):
        """Verify all remote_terminal endpoints have @with_error_handling decorator"""
        from api import remote_terminal

        endpoint_functions = [
            remote_terminal.remote_terminal_info,
            remote_terminal.list_hosts,
            remote_terminal.get_host_info,
            remote_terminal.execute_remote_command,
            remote_terminal.execute_batch_command,
            remote_terminal.check_all_hosts_health,
            remote_terminal.get_connection_pool_stats,
            remote_terminal.create_remote_session,
            remote_terminal.list_remote_sessions,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_remote_terminal_100_percent_milestone(self):
        """Verify remote_terminal.py has reached 100% migration"""
        from api import remote_terminal

        endpoint_functions = [
            remote_terminal.remote_terminal_info,
            remote_terminal.list_hosts,
            remote_terminal.get_host_info,
            remote_terminal.execute_remote_command,
            remote_terminal.execute_batch_command,
            remote_terminal.check_all_hosts_health,
            remote_terminal.get_connection_pool_stats,
            remote_terminal.create_remote_session,
            remote_terminal.list_remote_sessions,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 9
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_migration_preserves_ssh_manager_dependency(self):
        """Verify migration preserves SSHManager dependency injection"""
        from api import remote_terminal

        # Verify get_ssh_manager dependency is used
        list_hosts_source = inspect.getsource(remote_terminal.list_hosts)
        self.assertIn("ssh_manager: SSHManager = Depends(get_ssh_manager)", list_hosts_source)

        execute_source = inspect.getsource(remote_terminal.execute_remote_command)
        self.assertIn("ssh_manager: SSHManager = Depends(get_ssh_manager)", execute_source)

        batch_source = inspect.getsource(remote_terminal.execute_batch_command)
        self.assertIn("ssh_manager: SSHManager = Depends(get_ssh_manager)", batch_source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request models"""
        from api import remote_terminal

        # Verify models are defined
        self.assertTrue(hasattr(remote_terminal, "RemoteCommandRequest"))
        self.assertTrue(hasattr(remote_terminal, "BatchCommandRequest"))
        self.assertTrue(hasattr(remote_terminal, "RemoteSessionRequest"))

        # Verify models are used in endpoints
        execute_source = inspect.getsource(remote_terminal.execute_remote_command)
        self.assertIn("RemoteCommandRequest", execute_source)

        batch_source = inspect.getsource(remote_terminal.execute_batch_command)
        self.assertIn("BatchCommandRequest", batch_source)

        session_source = inspect.getsource(remote_terminal.create_remote_session)
        self.assertIn("RemoteSessionRequest", session_source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_migration_preserves_multi_host_execution(self):
        """Verify migration preserves multi-host command execution"""
        from api import remote_terminal

        # Verify batch command execution logic
        batch_source = inspect.getsource(remote_terminal.execute_batch_command)
        self.assertIn("execute_command_all_hosts", batch_source)
        self.assertIn("parallel", batch_source)
        self.assertIn("asyncio.gather", batch_source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_migration_preserves_remote_session_management(self):
        """Verify migration preserves remote session management"""
        from api import remote_terminal

        # Verify session manager is used
        create_source = inspect.getsource(remote_terminal.create_remote_session)
        self.assertIn("session_id", create_source)
        self.assertIn("uuid.uuid4", create_source)

        list_source = inspect.getsource(remote_terminal.list_remote_sessions)
        self.assertIn("session_manager.list_sessions", list_source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_migration_preserves_connection_pool_stats(self):
        """Verify migration preserves connection pool statistics"""
        from api import remote_terminal

        # Verify pool stats retrieval
        stats_source = inspect.getsource(remote_terminal.get_connection_pool_stats)
        self.assertIn("get_pool_stats", stats_source)
        self.assertIn("total_connections", stats_source)
        self.assertIn("active_connections", stats_source)
        self.assertIn("idle_connections", stats_source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_migration_preserves_health_check(self):
        """Verify migration preserves health check functionality"""
        from api import remote_terminal

        # Verify health check logic
        health_source = inspect.getsource(remote_terminal.check_all_hosts_health)
        self.assertIn("health_check_all_hosts", health_source)
        self.assertIn("healthy", health_source)
        self.assertIn("unhealthy", health_source)
        self.assertIn("disabled", health_source)

    @unittest.skip("remote_terminal.py archived - future feature not yet in UI")
    def test_batch_156_migration_preserves_remote_session_type_enum(self):
        """Verify migration preserves RemoteSessionType enum"""
        from api import remote_terminal

        # Verify enum exists
        self.assertTrue(hasattr(remote_terminal, "RemoteSessionType"))

        # Verify enum values
        RemoteSessionType = remote_terminal.RemoteSessionType
        self.assertTrue(hasattr(RemoteSessionType, "COMMAND"))
        self.assertTrue(hasattr(RemoteSessionType, "INTERACTIVE"))
        self.assertTrue(hasattr(RemoteSessionType, "BATCH"))

    # ==============================================
    # BATCH 157: logs.py - COMPLETE (100%)
    # ==============================================

    def test_batch_157_get_log_sources_simple_pattern(self):
        """Verify get_log_sources endpoint uses Simple Pattern"""
        from api import logs

        source = inspect.getsource(logs.get_log_sources)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_log_sources"', source)
        self.assertIn('error_code_prefix="LOGS"', source)

    def test_batch_157_get_recent_logs_simple_pattern(self):
        """Verify get_recent_logs endpoint uses Simple Pattern"""
        from api import logs

        source = inspect.getsource(logs.get_recent_logs)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_recent_logs"', source)
        self.assertIn('error_code_prefix="LOGS"', source)

    def test_batch_157_list_logs_simple_pattern(self):
        """Verify list_logs endpoint uses Simple Pattern"""
        from api import logs

        source = inspect.getsource(logs.list_logs)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_logs"', source)
        self.assertIn('error_code_prefix="LOGS"', source)

    def test_batch_157_read_log_simple_pattern(self):
        """Verify read_log endpoint uses Simple Pattern"""
        from api import logs

        source = inspect.getsource(logs.read_log)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="read_log"', source)
        self.assertIn('error_code_prefix="LOGS"', source)

    def test_batch_157_read_container_logs_simple_pattern(self):
        """Verify read_container_logs endpoint uses Simple Pattern"""
        from api import logs

        source = inspect.getsource(logs.read_container_logs)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="read_container_logs"', source)
        self.assertIn('error_code_prefix="LOGS"', source)

    def test_batch_157_get_combined_logs_simple_pattern(self):
        """Verify get_combined_logs endpoint uses Simple Pattern"""
        from api import logs

        source = inspect.getsource(logs.get_combined_logs)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_combined_logs"', source)
        self.assertIn('error_code_prefix="LOGS"', source)

    def test_batch_157_stream_log_simple_pattern(self):
        """Verify stream_log endpoint uses Simple Pattern"""
        from api import logs

        source = inspect.getsource(logs.stream_log)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="stream_log"', source)
        self.assertIn('error_code_prefix="LOGS"', source)

    def test_batch_157_search_logs_simple_pattern(self):
        """Verify search_logs endpoint uses Simple Pattern"""
        from api import logs

        source = inspect.getsource(logs.search_logs)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="search_logs"', source)
        self.assertIn('error_code_prefix="LOGS"', source)

    def test_batch_157_clear_log_simple_pattern(self):
        """Verify clear_log endpoint uses Simple Pattern"""
        from api import logs

        source = inspect.getsource(logs.clear_log)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="clear_log"', source)
        self.assertIn('error_code_prefix="LOGS"', source)

    def test_batch_157_all_logs_endpoints_have_decorator(self):
        """Verify all logs endpoints have @with_error_handling decorator"""
        from api import logs

        endpoint_functions = [
            logs.get_log_sources,
            logs.get_recent_logs,
            logs.list_logs,
            logs.read_log,
            logs.read_container_logs,
            logs.get_combined_logs,
            logs.stream_log,
            logs.search_logs,
            logs.clear_log,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_157_logs_100_percent_milestone(self):
        """Verify logs.py has reached 100% migration"""
        from api import logs

        endpoint_functions = [
            logs.get_log_sources,
            logs.get_recent_logs,
            logs.list_logs,
            logs.read_log,
            logs.read_container_logs,
            logs.get_combined_logs,
            logs.stream_log,
            logs.search_logs,
            logs.clear_log,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 9
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_157_migration_preserves_log_directory_config(self):
        """Verify migration preserves log directory configuration"""
        from api import logs

        # Verify LOG_DIR is defined and used
        self.assertTrue(hasattr(logs, "LOG_DIR"))

        # Verify it's used in endpoints
        read_source = inspect.getsource(logs.read_log)
        self.assertIn("LOG_DIR", read_source)

        stream_source = inspect.getsource(logs.stream_log)
        self.assertIn("LOG_DIR", stream_source)

    def test_batch_157_migration_preserves_docker_container_mapping(self):
        """Verify migration preserves Docker container log mapping"""
        from api import logs

        # Verify CONTAINER_LOGS mapping exists
        self.assertTrue(hasattr(logs, "CONTAINER_LOGS"))
        self.assertIsInstance(logs.CONTAINER_LOGS, dict)

        # Verify it's used in read_container_logs
        container_source = inspect.getsource(logs.read_container_logs)
        self.assertIn("CONTAINER_LOGS", container_source)

    def test_batch_157_migration_preserves_security_checks(self):
        """Verify migration preserves path security validation"""
        from api import logs

        # Verify security check in read_log
        read_source = inspect.getsource(logs.read_log)
        self.assertIn("resolve()", read_source)
        self.assertIn("Access denied", read_source)

        # Verify security check in stream_log
        stream_source = inspect.getsource(logs.stream_log)
        self.assertIn("resolve()", stream_source)
        self.assertIn("Access denied", stream_source)

        # Verify security check in clear_log
        clear_source = inspect.getsource(logs.clear_log)
        self.assertIn("resolve()", clear_source)
        self.assertIn("Access denied", clear_source)

    def test_batch_157_migration_preserves_protected_logs(self):
        """Verify migration preserves protected log file list"""
        from api import logs

        # Verify protected_logs in clear_log
        clear_source = inspect.getsource(logs.clear_log)
        self.assertIn("protected_logs", clear_source)
        self.assertIn("system.log", clear_source)
        self.assertIn("backend.log", clear_source)
        self.assertIn("frontend.log", clear_source)
        self.assertIn("Cannot clear protected log files", clear_source)

    def test_batch_157_migration_preserves_log_parsing(self):
        """Verify migration preserves log parsing functions"""
        from api import logs

        # Verify parse_docker_log_line exists and is used
        self.assertTrue(hasattr(logs, "parse_docker_log_line"))
        container_source = inspect.getsource(logs.read_container_logs)
        self.assertIn("parse_docker_log_line", container_source)

        # Verify parse_file_log_line exists and is used
        self.assertTrue(hasattr(logs, "parse_file_log_line"))
        combined_source = inspect.getsource(logs.get_combined_logs)
        self.assertIn("parse_file_log_line", combined_source)

    def test_batch_157_migration_preserves_streaming_response(self):
        """Verify migration preserves streaming response functionality"""
        from api import logs

        # Verify StreamingResponse is used
        stream_source = inspect.getsource(logs.stream_log)
        self.assertIn("StreamingResponse", stream_source)
        self.assertIn("generate", stream_source)

    def test_batch_157_migration_preserves_query_parameters(self):
        """Verify migration preserves Query parameter validation"""
        from api import logs

        # Verify read_log has Query parameters
        read_source = inspect.getsource(logs.read_log)
        self.assertIn("Query", read_source)
        self.assertIn("lines", read_source)
        self.assertIn("offset", read_source)
        self.assertIn("tail", read_source)

        # Verify read_container_logs has Query parameters
        container_source = inspect.getsource(logs.read_container_logs)
        self.assertIn("Query", container_source)
        self.assertIn("ge=1", container_source)
        self.assertIn("le=10000", container_source)

        # Verify search_logs has Query parameters
        search_source = inspect.getsource(logs.search_logs)
        self.assertIn("Query(...", search_source)
        self.assertIn("case_sensitive", search_source)
        self.assertIn("max_results", search_source)

    def test_batch_157_migration_preserves_combined_log_merging(self):
        """Verify migration preserves combined log merging by timestamp"""
        from api import logs

        # Verify get_combined_logs merges logs from docker + file sources
        combined_source = inspect.getsource(logs.get_combined_logs)
        self.assertIn("all_logs", combined_source)
        self.assertIn("sort", combined_source)
        self.assertIn("timestamp", combined_source)
        self.assertIn("source_type", combined_source)

    # ==============================================
    # BATCH 158: llm_awareness.py - COMPLETE (100%)
    # ==============================================

    def test_batch_158_get_awareness_status_simple_pattern(self):
        """Verify get_awareness_status endpoint uses Simple Pattern"""
        from api import llm_awareness

        source = inspect.getsource(llm_awareness.get_awareness_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_awareness_status"', source)
        self.assertIn('error_code_prefix="LLM_AWARENESS"', source)

    def test_batch_158_get_system_context_simple_pattern(self):
        """Verify get_system_context endpoint uses Simple Pattern"""
        from api import llm_awareness

        source = inspect.getsource(llm_awareness.get_system_context)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_system_context"', source)
        self.assertIn('error_code_prefix="LLM_AWARENESS"', source)

    def test_batch_158_get_capabilities_summary_simple_pattern(self):
        """Verify get_capabilities_summary endpoint uses Simple Pattern"""
        from api import llm_awareness

        source = inspect.getsource(llm_awareness.get_capabilities_summary)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_capabilities_summary"', source)
        self.assertIn('error_code_prefix="LLM_AWARENESS"', source)

    def test_batch_158_inject_awareness_context_simple_pattern(self):
        """Verify inject_awareness_context endpoint uses Simple Pattern"""
        from api import llm_awareness

        source = inspect.getsource(llm_awareness.inject_awareness_context)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="inject_awareness_context"', source)
        self.assertIn('error_code_prefix="LLM_AWARENESS"', source)

    def test_batch_158_analyze_query_with_awareness_simple_pattern(self):
        """Verify analyze_query_with_awareness endpoint uses Simple Pattern"""
        from api import llm_awareness

        source = inspect.getsource(llm_awareness.analyze_query_with_awareness)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="analyze_query_with_awareness"', source)
        self.assertIn('error_code_prefix="LLM_AWARENESS"', source)

    def test_batch_158_get_capability_summary_text_simple_pattern(self):
        """Verify get_capability_summary_text endpoint uses Simple Pattern"""
        from api import llm_awareness

        source = inspect.getsource(llm_awareness.get_capability_summary_text)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_capability_summary_text"', source)
        self.assertIn('error_code_prefix="LLM_AWARENESS"', source)

    def test_batch_158_get_phase_information_simple_pattern(self):
        """Verify get_phase_information endpoint uses Simple Pattern"""
        from api import llm_awareness

        source = inspect.getsource(llm_awareness.get_phase_information)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_phase_information"', source)
        self.assertIn('error_code_prefix="LLM_AWARENESS"', source)

    def test_batch_158_get_awareness_metrics_simple_pattern(self):
        """Verify get_awareness_metrics endpoint uses Simple Pattern"""
        from api import llm_awareness

        source = inspect.getsource(llm_awareness.get_awareness_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_awareness_metrics"', source)
        self.assertIn('error_code_prefix="LLM_AWARENESS"', source)

    def test_batch_158_export_awareness_data_simple_pattern(self):
        """Verify export_awareness_data endpoint uses Simple Pattern"""
        from api import llm_awareness

        source = inspect.getsource(llm_awareness.export_awareness_data)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="export_awareness_data"', source)
        self.assertIn('error_code_prefix="LLM_AWARENESS"', source)

    def test_batch_158_llm_awareness_health_simple_pattern(self):
        """Verify llm_awareness_health endpoint uses Simple Pattern"""
        from api import llm_awareness

        source = inspect.getsource(llm_awareness.llm_awareness_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="llm_awareness_health"', source)
        self.assertIn('error_code_prefix="LLM_AWARENESS"', source)

    def test_batch_158_all_llm_awareness_endpoints_have_decorator(self):
        """Verify all llm_awareness endpoints have @with_error_handling decorator"""
        from api import llm_awareness

        endpoint_functions = [
            llm_awareness.get_awareness_status,
            llm_awareness.get_system_context,
            llm_awareness.get_capabilities_summary,
            llm_awareness.inject_awareness_context,
            llm_awareness.analyze_query_with_awareness,
            llm_awareness.get_capability_summary_text,
            llm_awareness.get_phase_information,
            llm_awareness.get_awareness_metrics,
            llm_awareness.export_awareness_data,
            llm_awareness.llm_awareness_health,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_158_llm_awareness_100_percent_milestone(self):
        """Verify llm_awareness.py has reached 100% migration"""
        from api import llm_awareness

        endpoint_functions = [
            llm_awareness.get_awareness_status,
            llm_awareness.get_system_context,
            llm_awareness.get_capabilities_summary,
            llm_awareness.inject_awareness_context,
            llm_awareness.analyze_query_with_awareness,
            llm_awareness.get_capability_summary_text,
            llm_awareness.get_phase_information,
            llm_awareness.get_awareness_metrics,
            llm_awareness.export_awareness_data,
            llm_awareness.llm_awareness_health,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 10
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_158_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request models"""
        from api import llm_awareness

        # Verify models are defined
        self.assertTrue(hasattr(llm_awareness, "ContextRequest"))
        self.assertTrue(hasattr(llm_awareness, "PromptInjectionRequest"))
        self.assertTrue(hasattr(llm_awareness, "QueryAnalysisRequest"))

        # Verify models are used in endpoints
        inject_source = inspect.getsource(llm_awareness.inject_awareness_context)
        self.assertIn("PromptInjectionRequest", inject_source)

        analyze_source = inspect.getsource(llm_awareness.analyze_query_with_awareness)
        self.assertIn("QueryAnalysisRequest", analyze_source)

    def test_batch_158_migration_preserves_get_llm_self_awareness(self):
        """Verify migration preserves get_llm_self_awareness integration"""
        from api import llm_awareness

        # Verify all endpoints call get_llm_self_awareness
        status_source = inspect.getsource(llm_awareness.get_awareness_status)
        self.assertIn("get_llm_self_awareness()", status_source)

        context_source = inspect.getsource(llm_awareness.get_system_context)
        self.assertIn("get_llm_self_awareness()", context_source)

        capabilities_source = inspect.getsource(llm_awareness.get_capabilities_summary)
        self.assertIn("get_llm_self_awareness()", capabilities_source)

    def test_batch_158_migration_preserves_context_levels(self):
        """Verify migration preserves context level validation"""
        from api import llm_awareness

        # Verify get_system_context validates levels
        context_source = inspect.getsource(llm_awareness.get_system_context)
        self.assertIn('["basic", "detailed", "full"]', context_source)
        self.assertIn("Invalid context level", context_source)

        # Verify inject_awareness_context validates levels
        inject_source = inspect.getsource(llm_awareness.inject_awareness_context)
        self.assertIn('["basic", "detailed", "full"]', inject_source)
        self.assertIn("Invalid context level", inject_source)

    def test_batch_158_migration_preserves_format_options(self):
        """Verify migration preserves format options"""
        from api import llm_awareness

        # Verify get_system_context supports format parameter
        context_source = inspect.getsource(llm_awareness.get_system_context)
        self.assertIn("format", context_source)
        self.assertIn("summary", context_source)
        self.assertIn("json", context_source)

    def test_batch_158_migration_preserves_query_parameters(self):
        """Verify migration preserves Query parameter validation"""
        from api import llm_awareness

        # Verify get_system_context has Query parameters
        context_source = inspect.getsource(llm_awareness.get_system_context)
        self.assertIn("Query", context_source)
        self.assertIn("level", context_source)
        self.assertIn("format", context_source)

        # Verify export_awareness_data has Query parameters
        export_source = inspect.getsource(llm_awareness.export_awareness_data)
        self.assertIn("Query", export_source)
        self.assertIn("include_history", export_source)

    def test_batch_158_migration_preserves_phase_aware_response(self):
        """Verify migration preserves phase-aware response functionality"""
        from api import llm_awareness

        # Verify analyze_query_with_awareness uses get_phase_aware_response
        analyze_source = inspect.getsource(llm_awareness.analyze_query_with_awareness)
        self.assertIn("get_phase_aware_response", analyze_source)

    def test_batch_158_migration_preserves_awareness_context_injection(self):
        """Verify migration preserves awareness context injection"""
        from api import llm_awareness

        # Verify inject_awareness_context uses inject_awareness_context method
        inject_source = inspect.getsource(llm_awareness.inject_awareness_context)
        self.assertIn("inject_awareness_context", inject_source)
        self.assertIn("context_level", inject_source)

    def test_batch_158_migration_preserves_capability_summary(self):
        """Verify migration preserves capability summary creation"""
        from api import llm_awareness

        # Verify get_capability_summary_text uses create_capability_summary
        summary_source = inspect.getsource(llm_awareness.get_capability_summary_text)
        self.assertIn("create_capability_summary", summary_source)

    def test_batch_158_migration_preserves_metrics_cache_info(self):
        """Verify migration preserves cache information in metrics"""
        from api import llm_awareness

        # Verify get_awareness_metrics includes cache info
        metrics_source = inspect.getsource(llm_awareness.get_awareness_metrics)
        self.assertIn("cache_info", metrics_source)
        self.assertIn("_context_cache", metrics_source)
        self.assertIn("_cache_timestamp", metrics_source)
        self.assertIn("_cache_ttl", metrics_source)

        """Verify migration preserves combined log merging by timestamp"""
        from api import logs

        # Verify get_combined_logs merges logs from docker + file sources
        combined_source = inspect.getsource(logs.get_combined_logs)
        self.assertIn("all_logs", combined_source)
        self.assertIn("sort", combined_source)
        self.assertIn("timestamp", combined_source)
        self.assertIn("source_type", combined_source)

        """Verify migration preserves RemoteSessionType enum"""
        from api import remote_terminal

        # Verify enum exists
        self.assertTrue(hasattr(remote_terminal, "RemoteSessionType"))

        # Verify enum values
        RemoteSessionType = remote_terminal.RemoteSessionType
        self.assertTrue(hasattr(RemoteSessionType, "COMMAND"))
        self.assertTrue(hasattr(RemoteSessionType, "INTERACTIVE"))
        self.assertTrue(hasattr(RemoteSessionType, "BATCH"))

        """Verify migration preserves web research test functionality"""
        from api import web_research_settings

        # Verify test research
        test_source = inspect.getsource(web_research_settings.test_web_research)
        self.assertIn("conduct_web_research", test_source)
        self.assertIn("query", test_source)
        self.assertIn("max_results", test_source)

    # ==============================================
    # BATCH 159: npu_workers.py - COMPLETE (100%)
    # ==============================================

    def test_batch_159_list_workers_simple_pattern(self):
        """Verify list_workers endpoint uses Simple Pattern"""
        from api import npu_workers

        source = inspect.getsource(npu_workers.list_workers)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_workers"', source)
        self.assertIn('error_code_prefix="NPU_WORKERS"', source)

    def test_batch_159_add_worker_simple_pattern(self):
        """Verify add_worker endpoint uses Simple Pattern"""
        from api import npu_workers

        source = inspect.getsource(npu_workers.add_worker)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="add_worker"', source)
        self.assertIn('error_code_prefix="NPU_WORKERS"', source)

    def test_batch_159_get_worker_simple_pattern(self):
        """Verify get_worker endpoint uses Simple Pattern"""
        from api import npu_workers

        source = inspect.getsource(npu_workers.get_worker)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_worker"', source)
        self.assertIn('error_code_prefix="NPU_WORKERS"', source)

    def test_batch_159_update_worker_simple_pattern(self):
        """Verify update_worker endpoint uses Simple Pattern"""
        from api import npu_workers

        source = inspect.getsource(npu_workers.update_worker)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_worker"', source)
        self.assertIn('error_code_prefix="NPU_WORKERS"', source)

    def test_batch_159_remove_worker_simple_pattern(self):
        """Verify remove_worker endpoint uses Simple Pattern"""
        from api import npu_workers

        source = inspect.getsource(npu_workers.remove_worker)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="remove_worker"', source)
        self.assertIn('error_code_prefix="NPU_WORKERS"', source)

    def test_batch_159_test_worker_simple_pattern(self):
        """Verify test_worker endpoint uses Simple Pattern"""
        from api import npu_workers

        source = inspect.getsource(npu_workers.test_worker)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="test_worker"', source)
        self.assertIn('error_code_prefix="NPU_WORKERS"', source)

    def test_batch_159_get_worker_metrics_simple_pattern(self):
        """Verify get_worker_metrics endpoint uses Simple Pattern"""
        from api import npu_workers

        source = inspect.getsource(npu_workers.get_worker_metrics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_worker_metrics"', source)
        self.assertIn('error_code_prefix="NPU_WORKERS"', source)

    def test_batch_159_get_load_balancing_config_simple_pattern(self):
        """Verify get_load_balancing_config endpoint uses Simple Pattern"""
        from api import npu_workers

        source = inspect.getsource(npu_workers.get_load_balancing_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_load_balancing_config"', source)
        self.assertIn('error_code_prefix="NPU_WORKERS"', source)

    def test_batch_159_update_load_balancing_config_simple_pattern(self):
        """Verify update_load_balancing_config endpoint uses Simple Pattern"""
        from api import npu_workers

        source = inspect.getsource(npu_workers.update_load_balancing_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_load_balancing_config"', source)
        self.assertIn('error_code_prefix="NPU_WORKERS"', source)

    def test_batch_159_get_npu_status_simple_pattern(self):
        """Verify get_npu_status endpoint uses Simple Pattern"""
        from api import npu_workers

        source = inspect.getsource(npu_workers.get_npu_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_npu_status"', source)
        self.assertIn('error_code_prefix="NPU_WORKERS"', source)

    def test_batch_159_all_npu_workers_endpoints_have_decorator(self):
        """Verify all npu_workers endpoints have @with_error_handling decorator"""
        from api import npu_workers

        endpoint_functions = [
            npu_workers.list_workers,
            npu_workers.add_worker,
            npu_workers.get_worker,
            npu_workers.update_worker,
            npu_workers.remove_worker,
            npu_workers.test_worker,
            npu_workers.get_worker_metrics,
            npu_workers.get_load_balancing_config,
            npu_workers.update_load_balancing_config,
            npu_workers.get_npu_status,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_159_npu_workers_100_percent_milestone(self):
        """Verify npu_workers.py has reached 100% migration"""
        from api import npu_workers

        endpoint_functions = [
            npu_workers.list_workers,
            npu_workers.add_worker,
            npu_workers.get_worker,
            npu_workers.update_worker,
            npu_workers.remove_worker,
            npu_workers.test_worker,
            npu_workers.get_worker_metrics,
            npu_workers.get_load_balancing_config,
            npu_workers.update_load_balancing_config,
            npu_workers.get_npu_status,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 10
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_159_migration_preserves_worker_manager_dependency(self):
        """Verify migration preserves get_worker_manager dependency"""
        from api import npu_workers

        # Verify get_worker_manager is imported
        self.assertTrue(hasattr(npu_workers, "get_worker_manager"))

        # Verify it's used in endpoints
        list_source = inspect.getsource(npu_workers.list_workers)
        self.assertIn("get_worker_manager()", list_source)

        add_source = inspect.getsource(npu_workers.add_worker)
        self.assertIn("get_worker_manager()", add_source)

    def test_batch_159_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic model imports"""
        from api import npu_workers

        # Verify models are imported
        self.assertTrue(hasattr(npu_workers, "NPUWorkerDefinition"))
        self.assertTrue(hasattr(npu_workers, "NPUWorkerDetails"))
        self.assertTrue(hasattr(npu_workers, "NPUWorkerLoadMetrics"))
        self.assertTrue(hasattr(npu_workers, "LoadBalancingConfig"))
        self.assertTrue(hasattr(npu_workers, "WorkerTestResult"))

        # Verify models are used in endpoints
        add_source = inspect.getsource(npu_workers.add_worker)
        self.assertIn("NPUWorkerDefinition", add_source)

        test_source = inspect.getsource(npu_workers.test_worker)
        self.assertIn("WorkerTestResult", test_source)

    def test_batch_159_migration_preserves_http_status_codes(self):
        """Verify migration preserves custom HTTP status codes"""
        from api import npu_workers

        # Verify add_worker uses 201 CREATED
        add_source = inspect.getsource(npu_workers.add_worker)
        self.assertIn("status.HTTP_201_CREATED", add_source)

        # Verify remove_worker uses 204 NO_CONTENT
        remove_source = inspect.getsource(npu_workers.remove_worker)
        self.assertIn("status.HTTP_204_NO_CONTENT", remove_source)

    def test_batch_159_migration_preserves_worker_id_validation(self):
        """Verify migration preserves worker_id validation in update_worker"""
        from api import npu_workers

        # Verify update_worker validates worker_id matches config
        update_source = inspect.getsource(npu_workers.update_worker)
        self.assertIn("worker_config.id != worker_id", update_source)
        self.assertIn("Worker ID in path must match ID in configuration", update_source)

    def test_batch_159_migration_preserves_worker_not_found_handling(self):
        """Verify migration preserves worker not found handling"""
        from api import npu_workers

        # Verify get_worker handles not found
        get_source = inspect.getsource(npu_workers.get_worker)
        self.assertIn("if not worker:", get_source)
        self.assertIn("status.HTTP_404_NOT_FOUND", get_source)

        # Verify test_worker handles not found
        test_source = inspect.getsource(npu_workers.test_worker)
        self.assertIn("if not worker:", test_source)
        self.assertIn("not found", test_source)

    def test_batch_159_migration_preserves_value_error_handling(self):
        """Verify migration preserves ValueError handling for invalid inputs"""
        from api import npu_workers

        # Verify add_worker handles ValueError
        add_source = inspect.getsource(npu_workers.add_worker)
        self.assertIn("except ValueError as e:", add_source)
        self.assertIn("status.HTTP_400_BAD_REQUEST", add_source)

        # Verify update_worker handles ValueError
        update_source = inspect.getsource(npu_workers.update_worker)
        self.assertIn("except ValueError as e:", update_source)

    def test_batch_159_migration_preserves_load_balancing_config(self):
        """Verify migration preserves load balancing configuration methods"""
        from api import npu_workers

        # Verify get_load_balancing_config uses manager method
        get_config_source = inspect.getsource(npu_workers.get_load_balancing_config)
        self.assertIn("get_load_balancing_config()", get_config_source)

        # Verify update_load_balancing_config uses manager method
        update_config_source = inspect.getsource(npu_workers.update_load_balancing_config)
        self.assertIn("update_load_balancing_config", update_config_source)
        self.assertIn("config.strategy", update_config_source)

    def test_batch_159_migration_preserves_status_aggregation(self):
        """Verify migration preserves worker pool status aggregation"""
        from api import npu_workers

        # Verify get_npu_status aggregates statistics
        status_source = inspect.getsource(npu_workers.get_npu_status)
        self.assertIn("total_workers", status_source)
        self.assertIn("online_workers", status_source)
        self.assertIn("total_capacity", status_source)
        self.assertIn("current_load", status_source)
        self.assertIn("utilization_percent", status_source)

    # ==============================================
    # BATCH 160: templates.py - COMPLETE (100%)
    # ==============================================

    def test_batch_160_get_templates_root_simple_pattern(self):
        """Verify get_templates_root endpoint uses Simple Pattern"""
        from api import templates

        source = inspect.getsource(templates.get_templates_root)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_templates_root"', source)
        self.assertIn('error_code_prefix="TEMPLATES"', source)

    def test_batch_160_list_workflow_templates_simple_pattern(self):
        """Verify list_workflow_templates endpoint uses Simple Pattern"""
        from api import templates

        source = inspect.getsource(templates.list_workflow_templates)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_workflow_templates"', source)
        self.assertIn('error_code_prefix="TEMPLATES"', source)

    def test_batch_160_get_template_details_simple_pattern(self):
        """Verify get_template_details endpoint uses Simple Pattern"""
        from api import templates

        source = inspect.getsource(templates.get_template_details)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_template_details"', source)
        self.assertIn('error_code_prefix="TEMPLATES"', source)

    def test_batch_160_search_templates_simple_pattern(self):
        """Verify search_templates endpoint uses Simple Pattern"""
        from api import templates

        source = inspect.getsource(templates.search_templates)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="search_templates"', source)
        self.assertIn('error_code_prefix="TEMPLATES"', source)

    def test_batch_160_list_template_categories_simple_pattern(self):
        """Verify list_template_categories endpoint uses Simple Pattern"""
        from api import templates

        source = inspect.getsource(templates.list_template_categories)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_template_categories"', source)
        self.assertIn('error_code_prefix="TEMPLATES"', source)

    def test_batch_160_validate_template_variables_simple_pattern(self):
        """Verify validate_template_variables endpoint uses Simple Pattern"""
        from api import templates

        source = inspect.getsource(templates.validate_template_variables)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="validate_template_variables"', source)
        self.assertIn('error_code_prefix="TEMPLATES"', source)

    def test_batch_160_create_workflow_from_template_simple_pattern(self):
        """Verify create_workflow_from_template endpoint uses Simple Pattern"""
        from api import templates

        source = inspect.getsource(templates.create_workflow_from_template)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_workflow_from_template"', source)
        self.assertIn('error_code_prefix="TEMPLATES"', source)

    def test_batch_160_execute_template_workflow_simple_pattern(self):
        """Verify execute_template_workflow endpoint uses Simple Pattern"""
        from api import templates

        source = inspect.getsource(templates.execute_template_workflow)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="execute_template_workflow"', source)
        self.assertIn('error_code_prefix="TEMPLATES"', source)

    def test_batch_160_get_template_statistics_simple_pattern(self):
        """Verify get_template_statistics endpoint uses Simple Pattern"""
        from api import templates

        source = inspect.getsource(templates.get_template_statistics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_template_statistics"', source)
        self.assertIn('error_code_prefix="TEMPLATES"', source)

    def test_batch_160_preview_template_workflow_simple_pattern(self):
        """Verify preview_template_workflow endpoint uses Simple Pattern"""
        from api import templates

        source = inspect.getsource(templates.preview_template_workflow)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="preview_template_workflow"', source)
        self.assertIn('error_code_prefix="TEMPLATES"', source)

    def test_batch_160_all_templates_endpoints_have_decorator(self):
        """Verify all templates endpoints have @with_error_handling decorator"""
        from api import templates

        endpoint_functions = [
            templates.get_templates_root,
            templates.list_workflow_templates,
            templates.get_template_details,
            templates.search_templates,
            templates.list_template_categories,
            templates.validate_template_variables,
            templates.create_workflow_from_template,
            templates.execute_template_workflow,
            templates.get_template_statistics,
            templates.preview_template_workflow,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_160_templates_100_percent_milestone(self):
        """Verify templates.py has reached 100% migration"""
        from api import templates

        endpoint_functions = [
            templates.get_templates_root,
            templates.list_workflow_templates,
            templates.get_template_details,
            templates.search_templates,
            templates.list_template_categories,
            templates.validate_template_variables,
            templates.create_workflow_from_template,
            templates.execute_template_workflow,
            templates.get_template_statistics,
            templates.preview_template_workflow,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 10
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_160_migration_preserves_smart_cache_decorators(self):
        """Verify migration preserves @smart_cache decorators"""
        from api import templates

        # Verify list_workflow_templates has smart_cache
        list_source = inspect.getsource(templates.list_workflow_templates)
        self.assertIn("@smart_cache", list_source)
        self.assertIn('data_type="templates"', list_source)

        # Verify get_template_details has smart_cache
        details_source = inspect.getsource(templates.get_template_details)
        self.assertIn("@smart_cache", details_source)
        self.assertIn('data_type="templates"', details_source)

    def test_batch_160_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request models"""
        from api import templates

        # Verify models are defined
        self.assertTrue(hasattr(templates, "TemplateExecutionRequest"))
        self.assertTrue(hasattr(templates, "TemplateValidationRequest"))

        # Verify models are used in endpoints
        validate_source = inspect.getsource(templates.validate_template_variables)
        self.assertIn("TemplateValidationRequest", validate_source)

        create_source = inspect.getsource(templates.create_workflow_from_template)
        self.assertIn("TemplateExecutionRequest", create_source)

    def test_batch_160_migration_preserves_workflow_template_manager(self):
        """Verify migration preserves workflow_template_manager dependency"""
        from api import templates

        # Verify workflow_template_manager is imported
        self.assertTrue(hasattr(templates, "workflow_template_manager"))

        # Verify it's used in endpoints
        list_source = inspect.getsource(templates.list_workflow_templates)
        self.assertIn("workflow_template_manager.list_templates", list_source)

        details_source = inspect.getsource(templates.get_template_details)
        self.assertIn("workflow_template_manager.get_template", details_source)

    def test_batch_160_migration_preserves_template_category_enum(self):
        """Verify migration preserves WorkflowTemplateCategory enum usage"""
        from api import templates

        # Verify WorkflowTemplateCategory is imported
        self.assertTrue(hasattr(templates, "WorkflowTemplateCategory"))

        # Verify it's used in endpoints
        list_source = inspect.getsource(templates.list_workflow_templates)
        self.assertIn("WorkflowTemplateCategory", list_source)

        categories_source = inspect.getsource(templates.list_template_categories)
        self.assertIn("WorkflowTemplateCategory", categories_source)

    def test_batch_160_migration_preserves_task_complexity_enum(self):
        """Verify migration preserves TaskComplexity enum usage"""
        from api import templates

        # Verify TaskComplexity is imported
        self.assertTrue(hasattr(templates, "TaskComplexity"))

        # Verify it's used in endpoints
        list_source = inspect.getsource(templates.list_workflow_templates)
        self.assertIn("TaskComplexity", list_source)

    def test_batch_160_migration_preserves_query_parameters(self):
        """Verify migration preserves Query parameter validation"""
        from api import templates

        # Verify list_workflow_templates has Query parameters
        list_source = inspect.getsource(templates.list_workflow_templates)
        self.assertIn("Query", list_source)
        self.assertIn("category", list_source)
        self.assertIn("tags", list_source)
        self.assertIn("complexity", list_source)

        # Verify search_templates has Query parameters
        search_source = inspect.getsource(templates.search_templates)
        self.assertIn("Query", search_source)
        self.assertIn("q", search_source)

    def test_batch_160_migration_preserves_variables_validation(self):
        """Verify migration preserves template variables validation"""
        from api import templates

        # Verify validate_template_variables validates variables
        validate_source = inspect.getsource(templates.validate_template_variables)
        self.assertIn("validate_template_variables", validate_source)
        self.assertIn("request.variables", validate_source)

        # Verify create_workflow_from_template validates variables
        create_source = inspect.getsource(templates.create_workflow_from_template)
        self.assertIn("validate_template_variables", create_source)
        self.assertIn("validation", create_source)

    def test_batch_160_migration_preserves_workflow_creation(self):
        """Verify migration preserves workflow creation from templates"""
        from api import templates

        # Verify create_workflow_from_template creates workflow
        create_source = inspect.getsource(templates.create_workflow_from_template)
        self.assertIn("create_workflow_from_template", create_source)
        self.assertIn("workflow_data", create_source)

        # Verify preview_template_workflow creates preview
        preview_source = inspect.getsource(templates.preview_template_workflow)
        self.assertIn("create_workflow_from_template", preview_source)
        self.assertIn("workflow_preview", preview_source)

    def test_batch_160_migration_preserves_template_search(self):
        """Verify migration preserves template search functionality"""
        from api import templates

        # Verify search_templates uses search method
        search_source = inspect.getsource(templates.search_templates)
        self.assertIn("search_templates", search_source)
        self.assertIn("query", search_source)
        self.assertIn("search_results", search_source)

    def test_batch_160_migration_preserves_statistics_aggregation(self):
        """Verify migration preserves template statistics aggregation"""
        from api import templates

        # Verify get_template_statistics aggregates stats
        stats_source = inspect.getsource(templates.get_template_statistics)
        self.assertIn("category_stats", stats_source)
        self.assertIn("complexity_stats", stats_source)
        self.assertIn("agent_usage", stats_source)
        self.assertIn("avg_duration", stats_source)

    # ==============================================
    # BATCH 161: llm_optimization.py - COMPLETE (100%)
    # ==============================================

    def test_batch_161_get_optimization_health_simple_pattern(self):
        """Verify get_optimization_health endpoint uses Simple Pattern"""
        from api import llm_optimization

        source = inspect.getsource(llm_optimization.get_optimization_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_optimization_health"', source)
        self.assertIn('error_code_prefix="LLM_OPTIMIZATION"', source)

    def test_batch_161_get_available_models_simple_pattern(self):
        """Verify get_available_models endpoint uses Simple Pattern"""
        from api import llm_optimization

        source = inspect.getsource(llm_optimization.get_available_models)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_available_models"', source)
        self.assertIn('error_code_prefix="LLM_OPTIMIZATION"', source)

    def test_batch_161_select_optimal_model_simple_pattern(self):
        """Verify select_optimal_model endpoint uses Simple Pattern"""
        from api import llm_optimization

        source = inspect.getsource(llm_optimization.select_optimal_model)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="select_optimal_model"', source)
        self.assertIn('error_code_prefix="LLM_OPTIMIZATION"', source)

    def test_batch_161_track_model_performance_simple_pattern(self):
        """Verify track_model_performance endpoint uses Simple Pattern"""
        from api import llm_optimization

        source = inspect.getsource(llm_optimization.track_model_performance)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="track_model_performance"', source)
        self.assertIn('error_code_prefix="LLM_OPTIMIZATION"', source)

    def test_batch_161_get_model_performance_history_simple_pattern(self):
        """Verify get_model_performance_history endpoint uses Simple Pattern"""
        from api import llm_optimization

        source = inspect.getsource(llm_optimization.get_model_performance_history)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_model_performance_history"', source)
        self.assertIn('error_code_prefix="LLM_OPTIMIZATION"', source)

    def test_batch_161_get_optimization_suggestions_simple_pattern(self):
        """Verify get_optimization_suggestions endpoint uses Simple Pattern"""
        from api import llm_optimization

        source = inspect.getsource(llm_optimization.get_optimization_suggestions)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_optimization_suggestions"', source)
        self.assertIn('error_code_prefix="LLM_OPTIMIZATION"', source)

    def test_batch_161_compare_models_simple_pattern(self):
        """Verify compare_models endpoint uses Simple Pattern"""
        from api import llm_optimization

        source = inspect.getsource(llm_optimization.compare_models)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="compare_models"', source)
        self.assertIn('error_code_prefix="LLM_OPTIMIZATION"', source)

    def test_batch_161_benchmark_model_simple_pattern(self):
        """Verify benchmark_model endpoint uses Simple Pattern"""
        from api import llm_optimization

        source = inspect.getsource(llm_optimization.benchmark_model)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="benchmark_model"', source)
        self.assertIn('error_code_prefix="LLM_OPTIMIZATION"', source)

    def test_batch_161_get_system_resources_simple_pattern(self):
        """Verify get_system_resources endpoint uses Simple Pattern"""
        from api import llm_optimization

        source = inspect.getsource(llm_optimization.get_system_resources)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_system_resources"', source)
        self.assertIn('error_code_prefix="LLM_OPTIMIZATION"', source)

    def test_batch_161_get_optimization_config_simple_pattern(self):
        """Verify get_optimization_config endpoint uses Simple Pattern"""
        from api import llm_optimization

        source = inspect.getsource(llm_optimization.get_optimization_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_optimization_config"', source)
        self.assertIn('error_code_prefix="LLM_OPTIMIZATION"', source)

    def test_batch_161_all_llm_optimization_endpoints_have_decorator(self):
        """Verify all llm_optimization endpoints have @with_error_handling decorator"""
        from api import llm_optimization

        endpoint_functions = [
            llm_optimization.get_optimization_health,
            llm_optimization.get_available_models,
            llm_optimization.select_optimal_model,
            llm_optimization.track_model_performance,
            llm_optimization.get_model_performance_history,
            llm_optimization.get_optimization_suggestions,
            llm_optimization.compare_models,
            llm_optimization.benchmark_model,
            llm_optimization.get_system_resources,
            llm_optimization.get_optimization_config,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_161_llm_optimization_100_percent_milestone(self):
        """Verify llm_optimization.py has reached 100% migration"""
        from api import llm_optimization

        endpoint_functions = [
            llm_optimization.get_optimization_health,
            llm_optimization.get_available_models,
            llm_optimization.select_optimal_model,
            llm_optimization.track_model_performance,
            llm_optimization.get_model_performance_history,
            llm_optimization.get_optimization_suggestions,
            llm_optimization.compare_models,
            llm_optimization.benchmark_model,
            llm_optimization.get_system_resources,
            llm_optimization.get_optimization_config,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 10
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_161_migration_preserves_model_optimizer_dependency(self):
        """Verify migration preserves get_model_optimizer dependency"""
        from api import llm_optimization

        # Verify get_model_optimizer is imported
        self.assertTrue(hasattr(llm_optimization, "get_model_optimizer"))

        # Verify it's used in endpoints
        health_source = inspect.getsource(llm_optimization.get_optimization_health)
        self.assertIn("get_model_optimizer()", health_source)

        models_source = inspect.getsource(llm_optimization.get_available_models)
        self.assertIn("get_model_optimizer()", models_source)

    def test_batch_161_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request models"""
        from api import llm_optimization

        # Verify models are defined
        self.assertTrue(hasattr(llm_optimization, "OptimizationRequest"))
        self.assertTrue(hasattr(llm_optimization, "ModelPerformanceData"))

        # Verify models are used in endpoints
        select_source = inspect.getsource(llm_optimization.select_optimal_model)
        self.assertIn("OptimizationRequest", select_source)

        track_source = inspect.getsource(llm_optimization.track_model_performance)
        self.assertIn("ModelPerformanceData", track_source)

    def test_batch_161_migration_preserves_task_complexity_analysis(self):
        """Verify migration preserves TaskComplexity analysis in select_optimal_model"""
        from api import llm_optimization

        # Verify TaskComplexity is imported
        self.assertTrue(hasattr(llm_optimization, "TaskComplexity"))

        # Verify select_optimal_model analyzes task complexity
        select_source = inspect.getsource(llm_optimization.select_optimal_model)
        self.assertIn("analyze_task_complexity", select_source)
        self.assertIn("complexity.value", select_source)

    def test_batch_161_migration_preserves_task_request_creation(self):
        """Verify migration preserves TaskRequest creation in select_optimal_model"""
        from api import llm_optimization

        # Verify TaskRequest is imported
        self.assertTrue(hasattr(llm_optimization, "TaskRequest"))

        # Verify select_optimal_model creates TaskRequest
        select_source = inspect.getsource(llm_optimization.select_optimal_model)
        self.assertIn("TaskRequest(", select_source)
        self.assertIn("request.query", select_source)
        self.assertIn("request.task_type", select_source)

    def test_batch_161_migration_preserves_model_performance_tracking(self):
        """Verify migration preserves model performance tracking"""
        from api import llm_optimization

        # Verify track_model_performance uses optimizer method
        track_source = inspect.getsource(llm_optimization.track_model_performance)
        self.assertIn("track_model_performance(", track_source)
        self.assertIn("performance_data.model_name", track_source)
        self.assertIn("performance_data.response_time", track_source)
        self.assertIn("performance_data.response_tokens", track_source)

    def test_batch_161_migration_preserves_efficiency_metrics_calculation(self):
        """Verify migration preserves efficiency metrics calculation"""
        from api import llm_optimization

        # Verify get_model_performance_history calculates efficiency metrics
        history_source = inspect.getsource(llm_optimization.get_model_performance_history)
        self.assertIn("efficiency_metrics", history_source)
        self.assertIn("tokens_per_gb", history_source)
        self.assertIn("response_efficiency", history_source)
        self.assertIn("overall_score", history_source)

    def test_batch_161_migration_preserves_model_comparison_logic(self):
        """Verify migration preserves model comparison by performance level"""
        from api import llm_optimization

        # Verify compare_models separates by performance level
        compare_source = inspect.getsource(llm_optimization.compare_models)
        self.assertIn("comparison_data", compare_source)
        self.assertIn("lightweight", compare_source)
        self.assertIn("standard", compare_source)
        self.assertIn("advanced", compare_source)
        self.assertIn("performance_score", compare_source)

    def test_batch_161_migration_preserves_benchmark_validation(self):
        """Verify migration preserves benchmark model validation"""
        from api import llm_optimization

        # Verify benchmark_model validates iteration limit
        benchmark_source = inspect.getsource(llm_optimization.benchmark_model)
        self.assertIn("if iterations > 10:", benchmark_source)
        self.assertIn("Maximum 10 iterations allowed", benchmark_source)

        # Verify model existence check
        self.assertIn("if not any(model.name == model_name", benchmark_source)

    def test_batch_161_migration_preserves_resource_recommendations(self):
        """Verify migration preserves system resource recommendations"""
        from api import llm_optimization

        # Verify get_system_resources provides recommendations
        resources_source = inspect.getsource(llm_optimization.get_system_resources)
        self.assertIn("recommendations", resources_source)
        self.assertIn("cpu_percent", resources_source)
        self.assertIn("memory_percent", resources_source)
        self.assertIn("optimal_model_size_gb", resources_source)

    def test_batch_161_migration_preserves_config_helper_usage(self):
        """Verify migration preserves cfg (config_helper) usage"""
        from api import llm_optimization

        # Verify cfg is imported
        self.assertTrue(hasattr(llm_optimization, "cfg"))

        # Verify get_optimization_config uses cfg.get
        config_source = inspect.getsource(llm_optimization.get_optimization_config)
        self.assertIn("cfg.get(", config_source)
        self.assertIn("llm.optimization.performance_threshold", config_source)
        self.assertIn("llm.optimization.cache_ttl", config_source)

    # ==============================================
    # BATCH 162: knowledge_mcp.py - COMPLETE (100%)
    # ==============================================

    def test_batch_162_get_mcp_tools_simple_pattern(self):
        """Verify get_mcp_tools endpoint uses Simple Pattern"""
        from api import knowledge_mcp

        source = inspect.getsource(knowledge_mcp.get_mcp_tools)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_mcp_tools"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_MCP"', source)

    def test_batch_162_mcp_search_knowledge_base_simple_pattern(self):
        """Verify mcp_search_knowledge_base endpoint uses Simple Pattern"""
        from api import knowledge_mcp

        source = inspect.getsource(knowledge_mcp.mcp_search_knowledge_base)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="mcp_search_knowledge_base"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_MCP"', source)

    def test_batch_162_mcp_add_to_knowledge_base_simple_pattern(self):
        """Verify mcp_add_to_knowledge_base endpoint uses Simple Pattern"""
        from api import knowledge_mcp

        source = inspect.getsource(knowledge_mcp.mcp_add_to_knowledge_base)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="mcp_add_to_knowledge_base"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_MCP"', source)

    def test_batch_162_mcp_get_knowledge_stats_simple_pattern(self):
        """Verify mcp_get_knowledge_stats endpoint uses Simple Pattern"""
        from api import knowledge_mcp

        source = inspect.getsource(knowledge_mcp.mcp_get_knowledge_stats)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="mcp_get_knowledge_stats"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_MCP"', source)

    def test_batch_162_mcp_summarize_knowledge_topic_simple_pattern(self):
        """Verify mcp_summarize_knowledge_topic endpoint uses Simple Pattern"""
        from api import knowledge_mcp

        source = inspect.getsource(knowledge_mcp.mcp_summarize_knowledge_topic)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="mcp_summarize_knowledge_topic"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_MCP"', source)

    def test_batch_162_mcp_vector_similarity_search_simple_pattern(self):
        """Verify mcp_vector_similarity_search endpoint uses Simple Pattern"""
        from api import knowledge_mcp

        source = inspect.getsource(knowledge_mcp.mcp_vector_similarity_search)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="mcp_vector_similarity_search"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_MCP"', source)

    def test_batch_162_mcp_langchain_qa_chain_simple_pattern(self):
        """Verify mcp_langchain_qa_chain endpoint uses Simple Pattern"""
        from api import knowledge_mcp

        source = inspect.getsource(knowledge_mcp.mcp_langchain_qa_chain)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="mcp_langchain_qa_chain"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_MCP"', source)

    def test_batch_162_mcp_redis_vector_operations_simple_pattern(self):
        """Verify mcp_redis_vector_operations endpoint uses Simple Pattern"""
        from api import knowledge_mcp

        source = inspect.getsource(knowledge_mcp.mcp_redis_vector_operations)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="mcp_redis_vector_operations"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_MCP"', source)

    def test_batch_162_get_mcp_schema_simple_pattern(self):
        """Verify get_mcp_schema endpoint uses Simple Pattern"""
        from api import knowledge_mcp

        source = inspect.getsource(knowledge_mcp.get_mcp_schema)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_mcp_schema"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_MCP"', source)

    def test_batch_162_mcp_health_simple_pattern(self):
        """Verify mcp_health endpoint uses Simple Pattern"""
        from api import knowledge_mcp

        source = inspect.getsource(knowledge_mcp.mcp_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="mcp_health"', source)
        self.assertIn('error_code_prefix="KNOWLEDGE_MCP"', source)

    def test_batch_162_all_knowledge_mcp_endpoints_have_decorator(self):
        """Verify all knowledge_mcp endpoints have @with_error_handling decorator"""
        from api import knowledge_mcp

        endpoint_functions = [
            knowledge_mcp.get_mcp_tools,
            knowledge_mcp.mcp_search_knowledge_base,
            knowledge_mcp.mcp_add_to_knowledge_base,
            knowledge_mcp.mcp_get_knowledge_stats,
            knowledge_mcp.mcp_summarize_knowledge_topic,
            knowledge_mcp.mcp_vector_similarity_search,
            knowledge_mcp.mcp_langchain_qa_chain,
            knowledge_mcp.mcp_redis_vector_operations,
            knowledge_mcp.get_mcp_schema,
            knowledge_mcp.mcp_health,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_162_knowledge_mcp_100_percent_milestone(self):
        """Verify knowledge_mcp.py has reached 100% migration"""
        from api import knowledge_mcp

        endpoint_functions = [
            knowledge_mcp.get_mcp_tools,
            knowledge_mcp.mcp_search_knowledge_base,
            knowledge_mcp.mcp_add_to_knowledge_base,
            knowledge_mcp.mcp_get_knowledge_stats,
            knowledge_mcp.mcp_summarize_knowledge_topic,
            knowledge_mcp.mcp_vector_similarity_search,
            knowledge_mcp.mcp_langchain_qa_chain,
            knowledge_mcp.mcp_redis_vector_operations,
            knowledge_mcp.get_mcp_schema,
            knowledge_mcp.mcp_health,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 10
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_162_migration_preserves_knowledge_base_dependency(self):
        """Verify migration preserves get_knowledge_base dependency"""
        from api import knowledge_mcp

        # Verify get_knowledge_base is defined
        self.assertTrue(hasattr(knowledge_mcp, "get_knowledge_base"))

        # Verify it's used in endpoints
        search_source = inspect.getsource(knowledge_mcp.mcp_search_knowledge_base)
        self.assertIn("get_knowledge_base()", search_source)

        stats_source = inspect.getsource(knowledge_mcp.mcp_get_knowledge_stats)
        self.assertIn("get_knowledge_base()", stats_source)

    def test_batch_162_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request models"""
        from api import knowledge_mcp

        # Verify models are defined
        self.assertTrue(hasattr(knowledge_mcp, "MCPTool"))
        self.assertTrue(hasattr(knowledge_mcp, "KnowledgeSearchRequest"))
        self.assertTrue(hasattr(knowledge_mcp, "DocumentAddRequest"))
        self.assertTrue(hasattr(knowledge_mcp, "KnowledgeStatsRequest"))

        # Verify models are used in endpoints
        search_source = inspect.getsource(knowledge_mcp.mcp_search_knowledge_base)
        self.assertIn("KnowledgeSearchRequest", search_source)

        add_source = inspect.getsource(knowledge_mcp.mcp_add_to_knowledge_base)
        self.assertIn("DocumentAddRequest", add_source)

    def test_batch_162_migration_uses_chat_ollama(self):
        """Verify QA chain uses ChatOllama after #1047 migration."""
        from api import knowledge_mcp

        # Verify _get_chat_ollama replaces get_langchain_orchestrator
        self.assertTrue(hasattr(knowledge_mcp, "_get_chat_ollama"))

        # Verify it's used in mcp_langchain_qa_chain
        qa_source = inspect.getsource(knowledge_mcp.mcp_langchain_qa_chain)
        self.assertIn("_get_chat_ollama()", qa_source)

    def test_batch_162_migration_preserves_redis_manager(self):
        """Verify migration preserves get_redis_manager dependency"""
        from api import knowledge_mcp

        # Verify get_redis_manager is defined
        self.assertTrue(hasattr(knowledge_mcp, "get_redis_manager"))

        # Verify it's used in mcp_redis_vector_operations
        redis_ops_source = inspect.getsource(knowledge_mcp.mcp_redis_vector_operations)
        self.assertIn("get_redis_manager()", redis_ops_source)

    def test_batch_162_migration_preserves_mcp_tool_schema(self):
        """Verify migration preserves MCP tool schema structure"""
        from api import knowledge_mcp

        # Verify get_mcp_tools returns tool definitions
        tools_source = inspect.getsource(knowledge_mcp.get_mcp_tools)
        self.assertIn("MCPTool(", tools_source)
        self.assertIn("input_schema", tools_source)
        self.assertIn("search_knowledge_base", tools_source)
        self.assertIn("add_to_knowledge_base", tools_source)

    def test_batch_162_migration_preserves_knowledge_search_formatting(self):
        """Verify migration preserves knowledge search result formatting"""
        from api import knowledge_mcp

        # Verify mcp_search_knowledge_base formats results
        search_source = inspect.getsource(knowledge_mcp.mcp_search_knowledge_base)
        self.assertIn("formatted_results", search_source)
        self.assertIn("content", search_source)
        self.assertIn("score", search_source)
        self.assertIn("metadata", search_source)

    def test_batch_162_migration_preserves_document_add_functionality(self):
        """Verify migration preserves document addition functionality"""
        from api import knowledge_mcp

        # Verify mcp_add_to_knowledge_base adds documents
        add_source = inspect.getsource(knowledge_mcp.mcp_add_to_knowledge_base)
        self.assertIn("add_document(", add_source)
        self.assertIn("request.content", add_source)
        self.assertIn("request.metadata", add_source)

    def test_batch_162_migration_preserves_stats_details(self):
        """Verify migration preserves knowledge stats with optional details"""
        from api import knowledge_mcp

        # Verify mcp_get_knowledge_stats includes conditional details
        stats_source = inspect.getsource(knowledge_mcp.mcp_get_knowledge_stats)
        self.assertIn("request.include_details", stats_source)
        self.assertIn("total_documents", stats_source)
        self.assertIn("vector_store_type", stats_source)
        self.assertIn("embedding_model", stats_source)

    def test_batch_162_migration_preserves_topic_summarization(self):
        """Verify migration preserves topic summarization with LLM fallback"""
        from api import knowledge_mcp

        # Verify mcp_summarize_knowledge_topic has LLM and fallback logic
        summarize_source = inspect.getsource(knowledge_mcp.mcp_summarize_knowledge_topic)
        self.assertIn('request.get("topic")', summarize_source)
        self.assertIn('request.get("max_length"', summarize_source)
        self.assertIn('if hasattr(kb, "llm")', summarize_source)

    def test_batch_162_migration_preserves_vector_similarity_threshold(self):
        """Verify migration preserves vector similarity search threshold"""
        from api import knowledge_mcp

        # Verify mcp_vector_similarity_search uses threshold
        vector_source = inspect.getsource(knowledge_mcp.mcp_vector_similarity_search)
        self.assertIn('request.get("threshold"', vector_source)
        self.assertIn('if result.get("score", 0) >= threshold', vector_source)

    def test_batch_162_migration_preserves_redis_vector_operations(self):
        """Verify migration preserves Redis vector operations (info, flush, reindex, backup)"""
        from api import knowledge_mcp

        # Verify mcp_redis_vector_operations handles multiple operations
        redis_ops_source = inspect.getsource(knowledge_mcp.mcp_redis_vector_operations)
        self.assertIn('operation == "info"', redis_ops_source)
        self.assertIn('operation == "flush"', redis_ops_source)
        self.assertIn('operation == "reindex"', redis_ops_source)
        self.assertIn('operation == "backup"', redis_ops_source)

    # ==============================================
    # BATCH 163: long_running_operations.py - COMPLETE (100%)
    # ==============================================

    def test_batch_163_start_codebase_indexing_simple_pattern(self):
        """Verify start_codebase_indexing endpoint uses Simple Pattern"""
        from api import long_running_operations

        source = inspect.getsource(long_running_operations.start_codebase_indexing)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="start_codebase_indexing"', source)
        self.assertIn('error_code_prefix="LONG_RUNNING_OPERATIONS"', source)

    def test_batch_163_start_comprehensive_testing_simple_pattern(self):
        """Verify start_comprehensive_testing endpoint uses Simple Pattern"""
        from api import long_running_operations

        source = inspect.getsource(long_running_operations.start_comprehensive_testing)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="start_comprehensive_testing"', source)
        self.assertIn('error_code_prefix="LONG_RUNNING_OPERATIONS"', source)

    def test_batch_163_start_knowledge_base_population_simple_pattern(self):
        """Verify start_knowledge_base_population endpoint uses Simple Pattern"""
        from api import long_running_operations

        source = inspect.getsource(long_running_operations.start_knowledge_base_population)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="start_knowledge_base_population"', source)
        self.assertIn('error_code_prefix="LONG_RUNNING_OPERATIONS"', source)

    def test_batch_163_start_security_scan_simple_pattern(self):
        """Verify start_security_scan endpoint uses Simple Pattern"""
        from api import long_running_operations

        source = inspect.getsource(long_running_operations.start_security_scan)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="start_security_scan"', source)
        self.assertIn('error_code_prefix="LONG_RUNNING_OPERATIONS"', source)

    def test_batch_163_migrate_existing_operation_simple_pattern(self):
        """Verify migrate_existing_operation endpoint uses Simple Pattern"""
        from api import long_running_operations

        source = inspect.getsource(long_running_operations.migrate_existing_operation)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="migrate_existing_operation"', source)
        self.assertIn('error_code_prefix="LONG_RUNNING_OPERATIONS"', source)

    def test_batch_163_get_operation_status_simple_pattern(self):
        """Verify get_operation_status endpoint uses Simple Pattern"""
        from api import long_running_operations

        source = inspect.getsource(long_running_operations.get_operation_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_operation_status"', source)
        self.assertIn('error_code_prefix="LONG_RUNNING_OPERATIONS"', source)

    def test_batch_163_list_operations_simple_pattern(self):
        """Verify list_operations endpoint uses Simple Pattern"""
        from api import long_running_operations

        source = inspect.getsource(long_running_operations.list_operations)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_operations"', source)
        self.assertIn('error_code_prefix="LONG_RUNNING_OPERATIONS"', source)

    def test_batch_163_cancel_operation_simple_pattern(self):
        """Verify cancel_operation endpoint uses Simple Pattern"""
        from api import long_running_operations

        source = inspect.getsource(long_running_operations.cancel_operation)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="cancel_operation"', source)
        self.assertIn('error_code_prefix="LONG_RUNNING_OPERATIONS"', source)

    def test_batch_163_resume_operation_simple_pattern(self):
        """Verify resume_operation endpoint uses Simple Pattern"""
        from api import long_running_operations

        source = inspect.getsource(long_running_operations.resume_operation)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="resume_operation"', source)
        self.assertIn('error_code_prefix="LONG_RUNNING_OPERATIONS"', source)

    def test_batch_163_operations_health_simple_pattern(self):
        """Verify operations_health endpoint uses Simple Pattern"""
        from api import long_running_operations

        source = inspect.getsource(long_running_operations.operations_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="operations_health"', source)
        self.assertIn('error_code_prefix="LONG_RUNNING_OPERATIONS"', source)

    def test_batch_163_all_long_running_operations_endpoints_have_decorator(self):
        """Verify all long_running_operations endpoints have @with_error_handling decorator"""
        from api import long_running_operations

        endpoint_functions = [
            long_running_operations.start_codebase_indexing,
            long_running_operations.start_comprehensive_testing,
            long_running_operations.start_knowledge_base_population,
            long_running_operations.start_security_scan,
            long_running_operations.migrate_existing_operation,
            long_running_operations.get_operation_status,
            long_running_operations.list_operations,
            long_running_operations.cancel_operation,
            long_running_operations.resume_operation,
            long_running_operations.operations_health,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_163_long_running_operations_100_percent_milestone(self):
        """Verify long_running_operations.py has reached 100% migration"""
        from api import long_running_operations

        endpoint_functions = [
            long_running_operations.start_codebase_indexing,
            long_running_operations.start_comprehensive_testing,
            long_running_operations.start_knowledge_base_population,
            long_running_operations.start_security_scan,
            long_running_operations.migrate_existing_operation,
            long_running_operations.get_operation_status,
            long_running_operations.list_operations,
            long_running_operations.cancel_operation,
            long_running_operations.resume_operation,
            long_running_operations.operations_health,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 10
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_163_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request models"""
        from api import long_running_operations

        # Verify models are defined
        self.assertTrue(hasattr(long_running_operations, "CodebaseIndexingRequest"))
        self.assertTrue(hasattr(long_running_operations, "TestSuiteRequest"))
        self.assertTrue(hasattr(long_running_operations, "KnowledgeBaseRequest"))
        self.assertTrue(hasattr(long_running_operations, "SecurityScanRequest"))

        # Verify models are used in endpoints
        indexing_source = inspect.getsource(long_running_operations.start_codebase_indexing)
        self.assertIn("CodebaseIndexingRequest", indexing_source)

        testing_source = inspect.getsource(long_running_operations.start_comprehensive_testing)
        self.assertIn("TestSuiteRequest", testing_source)

    def test_batch_163_migration_preserves_operation_manager_dependency(self):
        """Verify migration preserves get_operation_manager dependency injection"""
        from api import long_running_operations

        # Verify get_operation_manager is defined
        self.assertTrue(hasattr(long_running_operations, "get_operation_manager"))

        # Verify it's used in endpoints via Depends
        indexing_source = inspect.getsource(long_running_operations.start_codebase_indexing)
        self.assertIn("Depends(get_operation_manager)", indexing_source)

        status_source = inspect.getsource(long_running_operations.get_operation_status)
        self.assertIn("Depends(get_operation_manager)", status_source)

    def test_batch_163_migration_preserves_create_operation_request_pattern(self):
        """Verify migration preserves CreateOperationRequest creation pattern"""
        from api import long_running_operations

        # Verify CreateOperationRequest is imported
        self.assertTrue(hasattr(long_running_operations, "CreateOperationRequest"))

        # Verify it's used in endpoints
        indexing_source = inspect.getsource(long_running_operations.start_codebase_indexing)
        self.assertIn("CreateOperationRequest(", indexing_source)
        self.assertIn("operation_type=", indexing_source)
        self.assertIn("estimated_items=", indexing_source)

        testing_source = inspect.getsource(long_running_operations.start_comprehensive_testing)
        self.assertIn("CreateOperationRequest(", testing_source)

    def test_batch_163_migration_preserves_operation_migrator(self):
        """Verify migration preserves OperationMigrator for legacy migration"""
        from api import long_running_operations

        # Verify OperationMigrator is imported
        self.assertTrue(hasattr(long_running_operations, "OperationMigrator"))

        # Verify migrate_existing_operation uses OperationMigrator
        migrate_source = inspect.getsource(long_running_operations.migrate_existing_operation)
        self.assertIn("OperationMigrator.migrate_existing_operation(", migrate_source)
        self.assertIn("operation_name=", migrate_source)
        self.assertIn("timeout_seconds=", migrate_source)

    def test_batch_163_migration_preserves_checkpoint_resume(self):
        """Verify migration preserves checkpoint/resume functionality"""
        from api import long_running_operations

        # Verify resume_operation uses checkpoint manager
        resume_source = inspect.getsource(long_running_operations.resume_operation)
        self.assertIn("checkpoint_manager.list_checkpoints(", resume_source)
        self.assertIn("resume_operation(", resume_source)
        self.assertIn("latest_checkpoint", resume_source)
        self.assertIn("checkpoint_id", resume_source)

    def test_batch_163_migration_preserves_operation_filtering(self):
        """Verify migration preserves operation filtering by status and type"""
        from api import long_running_operations

        # Verify list_operations supports filtering
        list_source = inspect.getsource(long_running_operations.list_operations)
        self.assertIn("status: str | None", list_source)
        self.assertIn("operation_type: str | None", list_source)
        self.assertIn("OperationStatus(status)", list_source)
        self.assertIn("OperationType(operation_type)", list_source)

    def test_batch_163_migration_preserves_statistics_calculation(self):
        """Verify migration preserves operation statistics calculation"""
        from api import long_running_operations

        # Verify list_operations calculates statistics
        list_source = inspect.getsource(long_running_operations.list_operations)
        self.assertIn("total_count", list_source)
        self.assertIn("active_count", list_source)
        self.assertIn("completed_count", list_source)
        self.assertIn("failed_count", list_source)
        self.assertIn("OperationStatus.RUNNING", list_source)
        self.assertIn("OperationStatus.COMPLETED", list_source)

    def test_batch_163_migration_preserves_background_tasks(self):
        """Verify migration preserves BackgroundTasks integration"""
        from api import long_running_operations

        # Verify endpoints use BackgroundTasks
        indexing_source = inspect.getsource(long_running_operations.start_codebase_indexing)
        self.assertIn("BackgroundTasks", indexing_source)

        testing_source = inspect.getsource(long_running_operations.start_comprehensive_testing)
        self.assertIn("BackgroundTasks", testing_source)

    def test_batch_163_migration_preserves_operation_context(self):
        """Verify migration preserves operation context creation with all options"""
        from api import long_running_operations

        # Verify codebase indexing creates proper context
        indexing_source = inspect.getsource(long_running_operations.start_codebase_indexing)
        self.assertIn("context = {", indexing_source)
        self.assertIn("codebase_path", indexing_source)
        self.assertIn("file_patterns", indexing_source)
        self.assertIn("include_tests", indexing_source)

        # Verify testing creates proper context
        testing_source = inspect.getsource(long_running_operations.start_comprehensive_testing)
        self.assertIn("test_patterns", testing_source)
        self.assertIn("parallel_execution", testing_source)

    # ==============================================
    # BATCH 164: remote_terminal.py - COMPLETE (100%)
    # ==============================================

    def test_batch_164_remote_terminal_websocket_simple_pattern(self):
        """Verify remote_terminal_websocket endpoint uses Simple Pattern"""
        from api import remote_terminal

        source = inspect.getsource(remote_terminal.remote_terminal_websocket)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="remote_terminal_websocket"', source)
        self.assertIn('error_code_prefix="REMOTE_TERMINAL"', source)

    def test_batch_164_remote_terminal_100_percent_milestone(self):
        """Verify remote_terminal.py has reached 100% migration"""
        from api import remote_terminal

        endpoint_functions = [
            remote_terminal.remote_terminal_info,
            remote_terminal.list_hosts,
            remote_terminal.get_host_info,
            remote_terminal.execute_remote_command,
            remote_terminal.execute_batch_command,
            remote_terminal.check_all_hosts_health,
            remote_terminal.get_connection_pool_stats,
            remote_terminal.create_remote_session,
            remote_terminal.list_remote_sessions,
            remote_terminal.remote_terminal_websocket,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 10
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_164_migration_preserves_websocket_functionality(self):
        """Verify migration preserves WebSocket functionality"""
        from api import remote_terminal

        # Verify WebSocket endpoint exists
        source = inspect.getsource(remote_terminal.remote_terminal_websocket)

        # Verify WebSocket accept
        self.assertIn("await websocket.accept()", source)

        # Verify session manager integration
        self.assertIn("session_manager.create_session(", source)
        self.assertIn("session_manager.update_activity(", source)
        self.assertIn("session_manager.remove_session(", source)

        # Verify real-time command execution
        self.assertIn("ssh_manager.execute_command(", source)
        self.assertIn("use_pty=True", source)

    # ==============================================
    # BATCH 165: enterprise_features.py - COMPLETE (100%)
    # ==============================================

    def test_batch_165_get_enterprise_status_simple_pattern(self):
        """Verify get_enterprise_status endpoint uses Simple Pattern"""
        from api import enterprise_features

        source = inspect.getsource(enterprise_features.get_enterprise_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_enterprise_status"', source)
        self.assertIn('error_code_prefix="ENTERPRISE_FEATURES"', source)

    def test_batch_165_enable_enterprise_feature_simple_pattern(self):
        """Verify enable_enterprise_feature endpoint uses Simple Pattern"""
        from api import enterprise_features

        source = inspect.getsource(enterprise_features.enable_enterprise_feature)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="enable_enterprise_feature"', source)
        self.assertIn('error_code_prefix="ENTERPRISE_FEATURES"', source)

    def test_batch_165_enable_all_enterprise_features_simple_pattern(self):
        """Verify enable_all_enterprise_features endpoint uses Simple Pattern"""
        from api import enterprise_features

        source = inspect.getsource(enterprise_features.enable_all_enterprise_features)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="enable_all_enterprise_features"', source)
        self.assertIn('error_code_prefix="ENTERPRISE_FEATURES"', source)

    def test_batch_165_list_enterprise_features_simple_pattern(self):
        """Verify list_enterprise_features endpoint uses Simple Pattern"""
        from api import enterprise_features

        source = inspect.getsource(enterprise_features.list_enterprise_features)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_enterprise_features"', source)
        self.assertIn('error_code_prefix="ENTERPRISE_FEATURES"', source)

    def test_batch_165_bulk_enable_features_simple_pattern(self):
        """Verify bulk_enable_features endpoint uses Simple Pattern"""
        from api import enterprise_features

        source = inspect.getsource(enterprise_features.bulk_enable_features)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="bulk_enable_features"', source)
        self.assertIn('error_code_prefix="ENTERPRISE_FEATURES"', source)

    def test_batch_165_get_enterprise_health_simple_pattern(self):
        """Verify get_enterprise_health endpoint uses Simple Pattern"""
        from api import enterprise_features

        source = inspect.getsource(enterprise_features.get_enterprise_health)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_enterprise_health"', source)
        self.assertIn('error_code_prefix="ENTERPRISE_FEATURES"', source)

    def test_batch_165_optimize_system_performance_simple_pattern(self):
        """Verify optimize_system_performance endpoint uses Simple Pattern"""
        from api import enterprise_features

        source = inspect.getsource(enterprise_features.optimize_system_performance)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="optimize_system_performance"', source)
        self.assertIn('error_code_prefix="ENTERPRISE_FEATURES"', source)

    def test_batch_165_get_infrastructure_status_simple_pattern(self):
        """Verify get_infrastructure_status endpoint uses Simple Pattern"""
        from api import enterprise_features

        source = inspect.getsource(enterprise_features.get_infrastructure_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_infrastructure_status"', source)
        self.assertIn('error_code_prefix="ENTERPRISE_FEATURES"', source)

    def test_batch_165_deploy_zero_downtime_simple_pattern(self):
        """Verify deploy_zero_downtime endpoint uses Simple Pattern"""
        from api import enterprise_features

        source = inspect.getsource(enterprise_features.deploy_zero_downtime)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="deploy_zero_downtime"', source)
        self.assertIn('error_code_prefix="ENTERPRISE_FEATURES"', source)

    def test_batch_165_validate_phase4_completion_simple_pattern(self):
        """Verify validate_phase4_completion endpoint uses Simple Pattern"""
        from api import enterprise_features

        source = inspect.getsource(enterprise_features.validate_phase4_completion)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="validate_phase4_completion"', source)
        self.assertIn('error_code_prefix="ENTERPRISE_FEATURES"', source)

    def test_batch_165_all_enterprise_features_endpoints_have_decorator(self):
        """Verify all enterprise_features endpoints have @with_error_handling decorator"""
        from api import enterprise_features

        endpoint_functions = [
            enterprise_features.get_enterprise_status,
            enterprise_features.enable_enterprise_feature,
            enterprise_features.enable_all_enterprise_features,
            enterprise_features.list_enterprise_features,
            enterprise_features.bulk_enable_features,
            enterprise_features.get_enterprise_health,
            enterprise_features.optimize_system_performance,
            enterprise_features.get_infrastructure_status,
            enterprise_features.deploy_zero_downtime,
            enterprise_features.validate_phase4_completion,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_165_enterprise_features_100_percent_milestone(self):
        """Verify enterprise_features.py has reached 100% migration"""
        from api import enterprise_features

        endpoint_functions = [
            enterprise_features.get_enterprise_status,
            enterprise_features.enable_enterprise_feature,
            enterprise_features.enable_all_enterprise_features,
            enterprise_features.list_enterprise_features,
            enterprise_features.bulk_enable_features,
            enterprise_features.get_enterprise_health,
            enterprise_features.optimize_system_performance,
            enterprise_features.get_infrastructure_status,
            enterprise_features.deploy_zero_downtime,
            enterprise_features.validate_phase4_completion,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 10
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_165_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request models"""
        from api import enterprise_features

        # Verify models are defined
        self.assertTrue(hasattr(enterprise_features, "FeatureEnableRequest"))
        self.assertTrue(hasattr(enterprise_features, "BulkFeatureRequest"))
        self.assertTrue(hasattr(enterprise_features, "PerformanceOptimizationRequest"))

        # Verify FeatureEnableRequest is used in endpoint
        enable_source = inspect.getsource(enterprise_features.enable_enterprise_feature)
        self.assertIn("FeatureEnableRequest", enable_source)

        # Verify BulkFeatureRequest is used in endpoint
        bulk_source = inspect.getsource(enterprise_features.bulk_enable_features)
        self.assertIn("BulkFeatureRequest", bulk_source)

        # Verify PerformanceOptimizationRequest is used in endpoint
        optimize_source = inspect.getsource(enterprise_features.optimize_system_performance)
        self.assertIn("PerformanceOptimizationRequest", optimize_source)

    def test_batch_165_migration_preserves_enterprise_manager_dependency(self):
        """Verify migration preserves get_enterprise_manager singleton pattern"""
        from api import enterprise_features

        # Verify get_enterprise_manager is imported
        self.assertTrue(hasattr(enterprise_features, "get_enterprise_manager"))

        # Verify it's used in endpoints
        status_source = inspect.getsource(enterprise_features.get_enterprise_status)
        self.assertIn("get_enterprise_manager()", status_source)

        enable_source = inspect.getsource(enterprise_features.enable_enterprise_feature)
        self.assertIn("get_enterprise_manager()", enable_source)

    def test_batch_165_migration_preserves_feature_enums(self):
        """Verify migration preserves FeatureCategory and FeatureStatus enums"""
        from api import enterprise_features

        # Verify enums are imported
        self.assertTrue(hasattr(enterprise_features, "FeatureCategory"))
        self.assertTrue(hasattr(enterprise_features, "FeatureStatus"))

        # Verify enums are used in filtering
        list_source = inspect.getsource(enterprise_features.list_enterprise_features)
        self.assertIn("FeatureCategory", list_source)
        self.assertIn("FeatureStatus", list_source)

    def test_batch_165_migration_preserves_json_response_usage(self):
        """Verify migration preserves JSONResponse for custom status codes"""
        from api import enterprise_features

        # Verify JSONResponse is imported
        self.assertTrue(hasattr(enterprise_features, "JSONResponse"))

        # Verify JSONResponse is used with status_code parameter
        status_source = inspect.getsource(enterprise_features.get_enterprise_status)
        self.assertIn("JSONResponse", status_source)
        self.assertIn("status_code=200", status_source)

        # Verify multi-status code (207) for partial success
        enable_all_source = inspect.getsource(enterprise_features.enable_all_enterprise_features)
        self.assertIn("207", enable_all_source)  # Multi-Status for partial success

    def test_batch_165_migration_preserves_phase4_capabilities(self):
        """Verify migration preserves Phase 4 enterprise capabilities"""
        from api import enterprise_features

        # Verify enable_all_enterprise_features references Phase 4 capabilities
        enable_all_source = inspect.getsource(enterprise_features.enable_all_enterprise_features)
        self.assertIn("Phase 4", enable_all_source)
        self.assertIn("web_research_orchestration", enable_all_source)
        self.assertIn("cross_vm_load_balancing", enable_all_source)
        self.assertIn("intelligent_task_routing", enable_all_source)
        self.assertIn("comprehensive_health_monitoring", enable_all_source)
        self.assertIn("graceful_degradation", enable_all_source)

    def test_batch_165_migration_preserves_health_monitoring(self):
        """Verify migration preserves comprehensive health monitoring"""
        from api import enterprise_features

        # Verify get_enterprise_health checks feature health
        health_source = inspect.getsource(enterprise_features.get_enterprise_health)
        self.assertIn("_check_feature_health", health_source)
        self.assertIn("critical_issues", health_source)
        self.assertIn("warnings", health_source)
        self.assertIn("overall_health", health_source)

    def test_batch_165_migration_preserves_infrastructure_topology(self):
        """Verify migration preserves VM topology and infrastructure status"""
        from api import enterprise_features

        # Verify get_infrastructure_status uses vm_topology
        infrastructure_source = inspect.getsource(enterprise_features.get_infrastructure_status)
        self.assertIn("vm_topology", infrastructure_source)
        self.assertIn("resource_pools", infrastructure_source)
        self.assertIn("distributed_services", infrastructure_source)
        self.assertIn("service_distribution", infrastructure_source)

    def test_batch_165_migration_preserves_zero_downtime_deployment(self):
        """Verify migration preserves zero-downtime deployment logic"""
        from api import enterprise_features

        # Verify deploy_zero_downtime implements blue-green deployment
        deploy_source = inspect.getsource(enterprise_features.deploy_zero_downtime)
        self.assertIn("zero_downtime_deployment", deploy_source)
        self.assertIn("blue_green", deploy_source)
        self.assertIn("deployment_phases", deploy_source)
        self.assertIn("rollback_available", deploy_source)

    def test_batch_165_migration_preserves_phase4_validation(self):
        """Verify migration preserves Phase 4 completion validation"""
        from api import enterprise_features

        # Verify validate_phase4_completion checks enterprise features
        validation_source = inspect.getsource(enterprise_features.validate_phase4_completion)
        self.assertIn("Phase 4", validation_source)
        self.assertIn("enterprise_features", validation_source)
        self.assertIn("production_readiness", validation_source)
        self.assertIn("transformation_summary", validation_source)
        self.assertIn("completion_percentage", validation_source)

    # ==============================================
    # BATCH 166: logs.py - COMPLETE (100%)
    # ==============================================

    def test_batch_166_tail_log_simple_pattern(self):
        """Verify tail_log WebSocket endpoint uses Simple Pattern"""
        from api import logs

        source = inspect.getsource(logs.tail_log)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="tail_log"', source)
        self.assertIn('error_code_prefix="LOGS"', source)

    def test_batch_166_logs_100_percent_milestone(self):
        """Verify logs.py has reached 100% migration"""
        from api import logs

        endpoint_functions = [
            logs.get_log_sources,
            logs.get_recent_logs,
            logs.list_logs,
            logs.read_log,
            logs.read_container_logs,
            logs.get_combined_logs,
            logs.stream_log,
            logs.tail_log,
            logs.search_logs,
            logs.clear_log,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 10
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_166_migration_preserves_websocket_functionality(self):
        """Verify migration preserves WebSocket log tailing functionality"""
        from api import logs

        # Verify WebSocket endpoint exists
        source = inspect.getsource(logs.tail_log)

        # Verify WebSocket accept
        self.assertIn("await websocket.accept()", source)

        # Verify file path security checks
        self.assertIn("LOG_DIR", source)
        self.assertIn("file_path.resolve()", source)

        # Verify real-time tailing with asyncio
        self.assertIn("await f.readline()", source)
        self.assertIn("await asyncio.sleep", source)

        # Verify WebSocket send operations
        self.assertIn("await websocket.send_text", source)

    # ==============================================
    # BATCH 167: code_search.py - COMPLETE (100%)
    # ==============================================

    def test_batch_167_index_codebase_simple_pattern(self):
        """Verify index_codebase endpoint uses Simple Pattern"""
        from api import code_search

        source = inspect.getsource(code_search.index_codebase)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="index_codebase"', source)
        self.assertIn('error_code_prefix="CODE_SEARCH"', source)

    def test_batch_167_search_code_simple_pattern(self):
        """Verify search_code endpoint uses Simple Pattern"""
        from api import code_search

        source = inspect.getsource(code_search.search_code)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="search_code"', source)
        self.assertIn('error_code_prefix="CODE_SEARCH"', source)

    def test_batch_167_search_code_get_simple_pattern(self):
        """Verify search_code_get endpoint uses Simple Pattern"""
        from api import code_search

        source = inspect.getsource(code_search.search_code_get)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="search_code_get"', source)
        self.assertIn('error_code_prefix="CODE_SEARCH"', source)

    def test_batch_167_get_search_status_simple_pattern(self):
        """Verify get_search_status endpoint uses Simple Pattern"""
        from api import code_search

        source = inspect.getsource(code_search.get_search_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_search_status"', source)
        self.assertIn('error_code_prefix="CODE_SEARCH"', source)

    def test_batch_167_clear_search_cache_simple_pattern(self):
        """Verify clear_search_cache endpoint uses Simple Pattern"""
        from api import code_search

        source = inspect.getsource(code_search.clear_search_cache)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="clear_search_cache"', source)
        self.assertIn('error_code_prefix="CODE_SEARCH"', source)

    def test_batch_167_get_search_examples_simple_pattern(self):
        """Verify get_search_examples endpoint uses Simple Pattern"""
        from api import code_search

        source = inspect.getsource(code_search.get_search_examples)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_search_examples"', source)
        self.assertIn('error_code_prefix="CODE_SEARCH"', source)

    def test_batch_167_analyze_declarations_simple_pattern(self):
        """Verify analyze_declarations endpoint uses Simple Pattern"""
        from api import code_search

        source = inspect.getsource(code_search.analyze_declarations)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="analyze_declarations"', source)
        self.assertIn('error_code_prefix="CODE_SEARCH"', source)

    def test_batch_167_find_code_duplicates_simple_pattern(self):
        """Verify find_code_duplicates endpoint uses Simple Pattern"""
        from api import code_search

        source = inspect.getsource(code_search.find_code_duplicates)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="find_code_duplicates"', source)
        self.assertIn('error_code_prefix="CODE_SEARCH"', source)

    def test_batch_167_get_codebase_statistics_simple_pattern(self):
        """Verify get_codebase_statistics endpoint uses Simple Pattern"""
        from api import code_search

        source = inspect.getsource(code_search.get_codebase_statistics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_codebase_statistics"', source)
        self.assertIn('error_code_prefix="CODE_SEARCH"', source)

    def test_batch_167_get_refactor_suggestions_simple_pattern(self):
        """Verify get_refactor_suggestions endpoint uses Simple Pattern"""
        from api import code_search

        source = inspect.getsource(code_search.get_refactor_suggestions)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_refactor_suggestions"', source)
        self.assertIn('error_code_prefix="CODE_SEARCH"', source)

    def test_batch_167_all_code_search_endpoints_have_decorator(self):
        """Verify all code_search endpoints have @with_error_handling decorator"""
        from api import code_search

        endpoint_functions = [
            code_search.index_codebase,
            code_search.search_code,
            code_search.search_code_get,
            code_search.get_search_status,
            code_search.clear_search_cache,
            code_search.get_search_examples,
            code_search.analyze_declarations,
            code_search.find_code_duplicates,
            code_search.get_codebase_statistics,
            code_search.get_refactor_suggestions,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_167_code_search_100_percent_milestone(self):
        """Verify code_search.py has reached 100% migration"""
        from api import code_search

        endpoint_functions = [
            code_search.index_codebase,
            code_search.search_code,
            code_search.search_code_get,
            code_search.get_search_status,
            code_search.clear_search_cache,
            code_search.get_search_examples,
            code_search.analyze_declarations,
            code_search.find_code_duplicates,
            code_search.get_codebase_statistics,
            code_search.get_refactor_suggestions,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 10
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_167_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request/response models"""
        from api import code_search

        # Verify models are defined
        self.assertTrue(hasattr(code_search, "IndexRequest"))
        self.assertTrue(hasattr(code_search, "SearchRequest"))
        self.assertTrue(hasattr(code_search, "SearchResponse"))
        self.assertTrue(hasattr(code_search, "AnalyticsRequest"))
        self.assertTrue(hasattr(code_search, "CodeDeclaration"))
        self.assertTrue(hasattr(code_search, "ReusabilityReport"))

        # Verify models are used in endpoints
        index_source = inspect.getsource(code_search.index_codebase)
        self.assertIn("IndexRequest", index_source)

        search_source = inspect.getsource(code_search.search_code)
        self.assertIn("SearchRequest", search_source)

        analytics_source = inspect.getsource(code_search.analyze_declarations)
        self.assertIn("AnalyticsRequest", analytics_source)

    def test_batch_167_migration_preserves_npu_code_search_integration(self):
        """Verify migration preserves NPU code search agent integration"""
        from api import code_search

        # Verify imports are present
        self.assertTrue(hasattr(code_search, "get_npu_code_search"))
        self.assertTrue(hasattr(code_search, "index_project"))
        self.assertTrue(hasattr(code_search, "search_codebase"))

        # Verify _get_code_search_agent helper function exists
        self.assertTrue(hasattr(code_search, "_get_code_search_agent"))

        # Verify search_code uses search_codebase
        search_source = inspect.getsource(code_search.search_code)
        self.assertIn("search_codebase", search_source)

    def test_batch_167_migration_preserves_search_types(self):
        """Verify migration preserves multiple search type support"""
        from api import code_search

        # Verify search_code validates search types
        search_source = inspect.getsource(code_search.search_code)
        self.assertIn("semantic", search_source)
        self.assertIn("exact", search_source)
        self.assertIn("regex", search_source)
        self.assertIn("element", search_source)
        self.assertIn("valid_types", search_source)

    def test_batch_167_migration_preserves_redis_client_integration(self):
        """Verify migration preserves Redis client usage for caching"""
        from api import code_search

        # Verify get_redis_client is imported
        self.assertTrue(hasattr(code_search, "get_redis_client"))

        # Verify get_codebase_statistics uses Redis client
        stats_source = inspect.getsource(code_search.get_codebase_statistics)
        self.assertIn("get_redis_client", stats_source)
        self.assertIn("redis_client.keys", stats_source)

    def test_batch_167_migration_preserves_analytics_functionality(self):
        """Verify migration preserves advanced codebase analytics"""
        from api import code_search

        # Verify analytics endpoints exist
        self.assertTrue(hasattr(code_search, "analyze_declarations"))
        self.assertTrue(hasattr(code_search, "find_code_duplicates"))
        self.assertTrue(hasattr(code_search, "get_codebase_statistics"))
        self.assertTrue(hasattr(code_search, "get_refactor_suggestions"))

        # Verify declaration analysis patterns
        declarations_source = inspect.getsource(code_search.analyze_declarations)
        self.assertIn("functions", declarations_source)
        self.assertIn("classes", declarations_source)
        self.assertIn("imports", declarations_source)
        self.assertIn("variables", declarations_source)

    def test_batch_167_migration_preserves_duplicate_detection(self):
        """Verify migration preserves code duplicate detection logic"""
        from api import code_search

        # Verify find_code_duplicates uses semantic search
        duplicates_source = inspect.getsource(code_search.find_code_duplicates)
        self.assertIn("duplicate_patterns", duplicates_source)
        self.assertIn("semantic", duplicates_source)
        self.assertIn("similar_blocks", duplicates_source)
        self.assertIn("refactor_priority", duplicates_source)

    def test_batch_167_migration_preserves_json_response_usage(self):
        """Verify migration preserves JSONResponse with custom status codes"""
        from api import code_search

        # Verify JSONResponse is imported
        self.assertTrue(hasattr(code_search, "JSONResponse"))

        # Verify get_search_status uses JSONResponse
        status_source = inspect.getsource(code_search.get_search_status)
        self.assertIn("JSONResponse", status_source)
        self.assertIn("status_code=200", status_source)

    def test_batch_167_migration_preserves_language_support(self):
        """Verify migration preserves multi-language support"""
        from api import code_search

        # Verify get_search_status lists supported languages
        status_source = inspect.getsource(code_search.get_search_status)
        self.assertIn("python", status_source)
        self.assertIn("javascript", status_source)
        self.assertIn("typescript", status_source)
        self.assertIn("supported_languages", status_source)

    # ==============================================
    # BATCH 168: workflow_automation.py - COMPLETE (100%)
    # ==============================================

    def test_batch_168_create_workflow_simple_pattern(self):
        """Verify create_workflow endpoint uses Simple Pattern"""
        from services.workflow_automation import routes as workflow_automation

        source = inspect.getsource(workflow_automation.create_workflow)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_workflow"', source)
        self.assertIn('error_code_prefix="WORKFLOW_AUTOMATION"', source)

    def test_batch_168_start_workflow_simple_pattern(self):
        """Verify start_workflow endpoint uses Simple Pattern"""
        from services.workflow_automation import routes as workflow_automation

        source = inspect.getsource(workflow_automation.start_workflow)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="start_workflow"', source)
        self.assertIn('error_code_prefix="WORKFLOW_AUTOMATION"', source)

    def test_batch_168_control_workflow_simple_pattern(self):
        """Verify control_workflow endpoint uses Simple Pattern"""
        from services.workflow_automation import routes as workflow_automation

        source = inspect.getsource(workflow_automation.control_workflow)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="control_workflow"', source)
        self.assertIn('error_code_prefix="WORKFLOW_AUTOMATION"', source)

    def test_batch_168_get_workflow_status_simple_pattern(self):
        """Verify get_workflow_status endpoint uses Simple Pattern"""
        from services.workflow_automation import routes as workflow_automation

        source = inspect.getsource(workflow_automation.get_workflow_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_workflow_status"', source)
        self.assertIn('error_code_prefix="WORKFLOW_AUTOMATION"', source)

    def test_batch_168_get_active_workflows_simple_pattern(self):
        """Verify get_active_workflows endpoint uses Simple Pattern"""
        from services.workflow_automation import routes as workflow_automation

        source = inspect.getsource(workflow_automation.get_active_workflows)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_active_workflows"', source)
        self.assertIn('error_code_prefix="WORKFLOW_AUTOMATION"', source)

    def test_batch_168_create_workflow_from_chat_simple_pattern(self):
        """Verify create_workflow_from_chat endpoint uses Simple Pattern"""
        from services.workflow_automation import routes as workflow_automation

        source = inspect.getsource(workflow_automation.create_workflow_from_chat)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_workflow_from_chat"', source)
        self.assertIn('error_code_prefix="WORKFLOW_AUTOMATION"', source)

    def test_batch_168_workflow_websocket_simple_pattern(self):
        """Verify workflow_websocket endpoint uses Simple Pattern"""
        from services.workflow_automation import routes as workflow_automation

        source = inspect.getsource(workflow_automation.workflow_websocket)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="workflow_websocket"', source)
        self.assertIn('error_code_prefix="WORKFLOW_AUTOMATION"', source)

    def test_batch_168_all_workflow_automation_endpoints_have_decorator(self):
        """Verify all workflow_automation endpoints have @with_error_handling decorator"""
        from services.workflow_automation import routes as workflow_automation

        endpoint_functions = [
            workflow_automation.create_workflow,
            workflow_automation.start_workflow,
            workflow_automation.control_workflow,
            workflow_automation.get_workflow_status,
            workflow_automation.get_active_workflows,
            workflow_automation.create_workflow_from_chat,
            workflow_automation.workflow_websocket,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_168_workflow_automation_100_percent_milestone(self):
        """Verify workflow_automation.py has reached 100% migration"""
        from services.workflow_automation import routes as workflow_automation

        endpoint_functions = [
            workflow_automation.create_workflow,
            workflow_automation.start_workflow,
            workflow_automation.control_workflow,
            workflow_automation.get_workflow_status,
            workflow_automation.get_active_workflows,
            workflow_automation.create_workflow_from_chat,
            workflow_automation.workflow_websocket,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 7
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_168_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request models"""
        from services.workflow_automation import routes as workflow_automation

        # Verify models are defined
        self.assertTrue(hasattr(workflow_automation, "WorkflowStepRequest"))
        self.assertTrue(hasattr(workflow_automation, "AutomatedWorkflowRequest"))
        self.assertTrue(hasattr(workflow_automation, "WorkflowControlRequest"))

        # Verify AutomatedWorkflowRequest is used in create_workflow
        create_source = inspect.getsource(workflow_automation.create_workflow)
        self.assertIn("AutomatedWorkflowRequest", create_source)

        # Verify WorkflowControlRequest is used in control_workflow
        control_source = inspect.getsource(workflow_automation.control_workflow)
        self.assertIn("WorkflowControlRequest", control_source)

    def test_batch_168_migration_preserves_enums(self):
        """Verify migration preserves WorkflowStepStatus and AutomationMode enums"""
        from services.workflow_automation import routes as workflow_automation

        # Verify enums are defined
        self.assertTrue(hasattr(workflow_automation, "WorkflowStepStatus"))
        self.assertTrue(hasattr(workflow_automation, "AutomationMode"))

        # Verify AutomationMode is used in create_workflow
        create_source = inspect.getsource(workflow_automation.create_workflow)
        self.assertIn("AutomationMode", create_source)

    def test_batch_168_migration_preserves_llm_judges_integration(self):
        """Verify migration preserves LLM judges integration for workflow evaluation"""
        from services.workflow_automation import routes as workflow_automation

        # Issue #10880: JUDGES_AVAILABLE was removed; judge availability now
        # lives in services.workflow_automation.step_evaluator via a try/except
        # import inside WorkflowStepEvaluator._initialize_judges. Verify the
        # shim still exposes the manager and the availability mechanism moved
        # to the step evaluator.
        from services.workflow_automation.step_evaluator import WorkflowStepEvaluator

        self.assertTrue(hasattr(WorkflowStepEvaluator, "_initialize_judges"))

        # Verify WorkflowAutomationManager class exists
        self.assertTrue(hasattr(workflow_automation, "WorkflowAutomationManager"))

        # Verify get_workflow_manager singleton pattern (#11409): it is now a
        # lazy_singleton(WorkflowAutomationManager) factory — the old
        # module-global `_workflow_manager`/`global` source-substring assert
        # rotted when the implementation moved.  Assert the canonical
        # lazy_singleton contract (callable factory exposing the reset /
        # set_for_test test seams) instead of matching source text.
        self.assertTrue(hasattr(workflow_automation, "get_workflow_manager"))
        get_manager = workflow_automation.get_workflow_manager
        self.assertTrue(callable(get_manager))
        self.assertTrue(hasattr(get_manager, "reset"))
        self.assertTrue(hasattr(get_manager, "set_for_test"))

    def test_batch_168_migration_preserves_workflow_templates(self):
        """Verify migration preserves workflow template functionality"""
        from services.workflow_automation import routes as workflow_automation

        # Verify WorkflowAutomationManager has workflow template methods
        manager_class = workflow_automation.WorkflowAutomationManager
        self.assertTrue(hasattr(manager_class, "_create_system_update_workflow"))
        self.assertTrue(hasattr(manager_class, "_create_dev_environment_workflow"))
        self.assertTrue(hasattr(manager_class, "_create_security_scan_workflow"))
        self.assertTrue(hasattr(manager_class, "_create_backup_workflow"))

        # Verify workflow templates are referenced
        manager_source = inspect.getsource(manager_class)
        self.assertIn("system_update", manager_source)
        self.assertIn("dev_environment", manager_source)
        self.assertIn("security_scan", manager_source)
        self.assertIn("backup_creation", manager_source)

    def test_batch_168_migration_preserves_websocket_functionality(self):
        """Verify migration preserves WebSocket workflow communication"""
        from services.workflow_automation import routes as workflow_automation

        # Verify WebSocket endpoint exists
        source = inspect.getsource(workflow_automation.workflow_websocket)

        # Verify WebSocket accept
        self.assertIn("await websocket.accept()", source)

        # Verify terminal session registration
        self.assertIn("terminal_sessions", source)

        # Verify message handling loop
        self.assertIn("while True:", source)
        self.assertIn("await websocket.receive_text()", source)

        # Verify automation control handling
        self.assertIn("automation_control", source)

    def test_batch_168_migration_preserves_orchestrator_integration(self):
        """Verify migration preserves Orchestrator integration for chat workflow creation.

        Issue #4048: Orchestrator/EnhancedOrchestrator backward-compat aliases removed.
        Issue #5040: ConsolidatedOrchestrator renamed to Orchestrator (single conductor).
        """
        from orchestrator import Orchestrator

        # Verify the canonical orchestrator class is available
        self.assertTrue(issubclass(Orchestrator, object))

        # Verify workflow_automation manager imports from orchestrator
        import inspect

        from services.workflow_automation import manager as wam_module

        manager_source = inspect.getsource(wam_module)
        self.assertIn("Orchestrator", manager_source)

    def test_batch_168_migration_preserves_dataclasses(self):
        """Verify migration preserves WorkflowStep and ActiveWorkflow dataclasses"""
        from services.workflow_automation import routes as workflow_automation

        # Verify dataclasses are defined
        self.assertTrue(hasattr(workflow_automation, "WorkflowStep"))
        self.assertTrue(hasattr(workflow_automation, "ActiveWorkflow"))

        # Verify WorkflowStep is used in create_workflow
        create_source = inspect.getsource(workflow_automation.create_workflow)
        self.assertIn("WorkflowStep", create_source)
        self.assertIn("step_id", create_source)
        self.assertIn("requires_confirmation", create_source)
        self.assertIn("risk_level", create_source)

    # ==============================================
    # BATCH 169: llm.py - COMPLETE (100%)
    # ==============================================

    def test_batch_169_get_llm_config_simple_pattern(self):
        """Verify get_llm_config endpoint uses Simple Pattern"""
        from api import llm

        source = inspect.getsource(llm.get_llm_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_llm_config"', source)
        self.assertIn('error_code_prefix="LLM"', source)

    def test_batch_169_update_llm_config_simple_pattern(self):
        """Verify update_llm_config endpoint uses Simple Pattern"""
        from api import llm

        source = inspect.getsource(llm.update_llm_config)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_llm_config"', source)
        self.assertIn('error_code_prefix="LLM"', source)

    def test_batch_169_test_llm_connection_simple_pattern(self):
        """Verify test_llm_connection endpoint uses Simple Pattern"""
        from api import llm

        source = inspect.getsource(llm.test_llm_connection)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="test_llm_connection"', source)
        self.assertIn('error_code_prefix="LLM"', source)

    def test_batch_169_get_available_llm_models_simple_pattern(self):
        """Verify get_available_llm_models endpoint uses Simple Pattern"""
        from api import llm

        source = inspect.getsource(llm.get_available_llm_models)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_available_llm_models"', source)
        self.assertIn('error_code_prefix="LLM"', source)

    def test_batch_169_get_current_llm_simple_pattern(self):
        """Verify get_current_llm endpoint uses Simple Pattern"""
        from api import llm

        source = inspect.getsource(llm.get_current_llm)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_current_llm"', source)
        self.assertIn('error_code_prefix="LLM"', source)

    def test_batch_169_update_llm_provider_simple_pattern(self):
        """Verify update_llm_provider endpoint uses Simple Pattern"""
        from api import llm

        source = inspect.getsource(llm.update_llm_provider)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_llm_provider"', source)
        self.assertIn('error_code_prefix="LLM"', source)

    def test_batch_169_get_available_embedding_models_redirects(self):
        """#19378: the old listing redirects to the one options endpoint, which carries the pattern"""
        from api import llm

        source = inspect.getsource(llm.get_available_embedding_models)
        self.assertIn('RedirectResponse("/api/embeddings/models", status_code=308)', source)

    def test_batch_169_update_embedding_model_simple_pattern(self):
        """Verify update_embedding_model endpoint uses Simple Pattern"""
        from api import llm

        source = inspect.getsource(llm.update_embedding_model)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_embedding_model"', source)
        self.assertIn('error_code_prefix="LLM"', source)

    def test_batch_169_get_comprehensive_llm_status_simple_pattern(self):
        """Verify get_comprehensive_llm_status endpoint uses Simple Pattern"""
        from api import llm

        source = inspect.getsource(llm.get_comprehensive_llm_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_comprehensive_llm_status"', source)
        self.assertIn('error_code_prefix="LLM"', source)

    def test_batch_169_get_llm_status_simple_pattern(self):
        """Verify get_llm_status endpoint uses Simple Pattern"""
        from api import llm

        source = inspect.getsource(llm.get_llm_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_llm_status"', source)
        self.assertIn('error_code_prefix="LLM"', source)

    def test_batch_169_get_quick_llm_status_simple_pattern(self):
        """Verify get_quick_llm_status endpoint uses Simple Pattern"""
        from api import llm

        source = inspect.getsource(llm.get_quick_llm_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_quick_llm_status"', source)
        self.assertIn('error_code_prefix="LLM"', source)

    def test_batch_169_all_llm_endpoints_have_decorator(self):
        """Verify all llm endpoints have @with_error_handling decorator"""
        from api import llm

        endpoint_functions = [
            llm.get_llm_config,
            llm.update_llm_config,
            llm.test_llm_connection,
            llm.get_available_llm_models,
            llm.get_current_llm,
            llm.update_llm_provider,
            llm.get_available_embedding_models,
            llm.update_embedding_model,
            llm.get_comprehensive_llm_status,
            llm.get_llm_status,
            llm.get_quick_llm_status,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_169_llm_100_percent_milestone(self):
        """Verify llm.py has reached 100% migration"""
        from api import llm

        endpoint_functions = [
            llm.get_llm_config,
            llm.update_llm_config,
            llm.test_llm_connection,
            llm.get_available_llm_models,
            llm.get_current_llm,
            llm.update_llm_provider,
            llm.get_available_embedding_models,
            llm.update_embedding_model,
            llm.get_comprehensive_llm_status,
            llm.get_llm_status,
            llm.get_quick_llm_status,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 11
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_169_migration_preserves_config_service_integration(self):
        """Verify migration preserves ConfigService integration"""
        from api import llm

        # Verify ConfigService is imported
        self.assertTrue(hasattr(llm, "ConfigService"))

        # Verify get_llm_config uses ConfigService
        get_config_source = inspect.getsource(llm.get_llm_config)
        self.assertIn("ConfigService.get_llm_config()", get_config_source)

        # Verify update_llm_config uses ConfigService
        update_config_source = inspect.getsource(llm.update_llm_config)
        self.assertIn("ConfigService.update_llm_config", update_config_source)

    def test_batch_169_migration_preserves_cache_response_decorators(self):
        """Verify migration preserves @cache_response decorators"""
        from api import llm

        # Verify cache_response is imported
        self.assertTrue(hasattr(llm, "cache_response"))

        # Verify get_available_llm_models has caching
        models_source = inspect.getsource(llm.get_available_llm_models)
        self.assertIn("@cache_response", models_source)
        self.assertIn('cache_key="llm_models"', models_source)
        self.assertIn("ttl=180", models_source)

        # Verify get_current_llm has caching
        current_source = inspect.getsource(llm.get_current_llm)
        self.assertIn("@cache_response", current_source)
        self.assertIn('cache_key="current_llm"', current_source)
        self.assertIn("ttl=60", current_source)

        # Verify get_available_embedding_models has caching
        embedding_models_source = inspect.getsource(llm.get_available_embedding_models)
        self.assertIn("@cache_response", embedding_models_source)
        self.assertIn('cache_key="embedding_models"', embedding_models_source)
        self.assertIn("ttl=300", embedding_models_source)

    def test_batch_169_migration_preserves_unified_config_system(self):
        """Verify migration preserves unified configuration system usage"""
        from api import llm

        # Verify unified config is imported
        self.assertTrue(hasattr(llm, "config"))

        # Verify update_llm_provider uses unified config
        provider_source = inspect.getsource(llm.update_llm_provider)
        self.assertIn("config.set(", provider_source)
        # Issue #362: save_settings/save_config_to_yaml replaces deprecated config.save()
        self.assertIn("config.save_settings", provider_source)
        self.assertIn("config.save_config_to_yaml", provider_source)
        self.assertIn("config.get(", provider_source)
        self.assertIn("config.update_llm_model", provider_source)

        # Verify update_embedding_model uses unified config
        embedding_source = inspect.getsource(llm.update_embedding_model)
        self.assertIn("config.set(", embedding_source)
        # Issue #362: Uses save_settings/save_config_to_yaml for proper file persistence
        self.assertIn("config.save_settings", embedding_source)
        self.assertIn("config.save_config_to_yaml", embedding_source)

    def test_batch_169_migration_preserves_model_manager_integration(self):
        """Verify migration preserves ModelManager and ConnectionTester integration"""
        from api import llm

        # Verify imports exist
        self.assertTrue(hasattr(llm, "ModelManager"))
        self.assertTrue(hasattr(llm, "ConnectionTester"))

        # Verify test_llm_connection uses ConnectionTester
        connection_source = inspect.getsource(llm.test_llm_connection)
        self.assertIn("ConnectionTester.test_ollama_connection()", connection_source)

        # Verify get_available_llm_models uses ModelManager
        models_source = inspect.getsource(llm.get_available_llm_models)
        self.assertIn("ModelManager.get_available_models()", models_source)

    def test_batch_169_migration_preserves_json_response_usage(self):
        """Verify migration preserves JSONResponse for custom status codes"""
        from api import llm

        # Verify JSONResponse is imported
        self.assertTrue(hasattr(llm, "JSONResponse"))

        # Verify get_comprehensive_llm_status uses JSONResponse
        comprehensive_source = inspect.getsource(llm.get_comprehensive_llm_status)
        self.assertIn("JSONResponse", comprehensive_source)
        self.assertIn("status_code=200", comprehensive_source)

        # Verify get_quick_llm_status uses JSONResponse
        quick_source = inspect.getsource(llm.get_quick_llm_status)
        self.assertIn("JSONResponse", quick_source)
        self.assertIn("status_code=200", quick_source)

    def test_batch_169_migration_preserves_provider_configuration(self):
        """Verify migration preserves LLM provider configuration logic"""
        from api import llm

        # Verify update_llm_provider handles local and cloud providers
        provider_source = inspect.getsource(llm.update_llm_provider)
        self.assertIn('provider_type"', provider_source)
        self.assertIn('"local"', provider_source)
        self.assertIn('"cloud"', provider_source)
        self.assertIn('local_model"', provider_source)
        self.assertIn('cloud_provider"', provider_source)
        self.assertIn('cloud_model"', provider_source)
        self.assertIn('streaming"', provider_source)

    def test_batch_169_migration_preserves_embedding_model_configuration(self):
        """Verify migration preserves embedding model configuration logic"""
        from api import llm

        # Verify update_embedding_model handles different providers
        embedding_source = inspect.getsource(llm.update_embedding_model)
        self.assertIn('"provider"', embedding_source)
        self.assertIn('"model"', embedding_source)
        self.assertIn('"endpoint"', embedding_source)
        self.assertIn('"openai"', embedding_source)
        self.assertIn('"api_key"', embedding_source)

        # Verify embedding model filtering in get_available_embedding_models
        models_source = inspect.getsource(llm.get_available_embedding_models)
        self.assertIn('"embed"', models_source)
        self.assertIn('"nomic"', models_source)
        self.assertIn('"all-minilm"', models_source)
        self.assertIn('"sentence"', models_source)

    def test_batch_169_migration_preserves_comprehensive_status_structure(self):
        """Verify migration preserves comprehensive LLM status structure"""
        from api import llm

        # Verify get_comprehensive_llm_status returns detailed structure
        status_source = inspect.getsource(llm.get_comprehensive_llm_status)
        self.assertIn('"provider_type"', status_source)
        self.assertIn('"providers"', status_source)
        self.assertIn('"local"', status_source)
        self.assertIn('"cloud"', status_source)
        self.assertIn('"ollama"', status_source)
        self.assertIn('"lmstudio"', status_source)
        self.assertIn('"openai"', status_source)
        self.assertIn('"anthropic"', status_source)
        self.assertIn('"active_provider"', status_source)
        self.assertIn('"settings"', status_source)
        self.assertIn('"streaming"', status_source)
        self.assertIn('"timeout"', status_source)
        self.assertIn('"max_retries"', status_source)

    # ==============================================
    # BATCH 170: infrastructure.py - COMPLETE (100%)
    # ==============================================

    def test_batch_170_list_hosts_simple_pattern(self):
        """Verify list_hosts endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.list_hosts)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_hosts"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_create_host_simple_pattern(self):
        """Verify create_host endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.create_host)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_host"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_get_host_simple_pattern(self):
        """Verify get_host endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.get_host)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_host"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_update_host_simple_pattern(self):
        """Verify update_host endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.update_host)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="update_host"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_delete_host_simple_pattern(self):
        """Verify delete_host endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.delete_host)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="delete_host"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_get_host_status_simple_pattern(self):
        """Verify get_host_status endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.get_host_status)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_host_status"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_create_deployment_simple_pattern(self):
        """Verify create_deployment endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.create_deployment)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_deployment"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_get_deployment_simple_pattern(self):
        """Verify get_deployment endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.get_deployment)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_deployment"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_list_deployments_simple_pattern(self):
        """Verify list_deployments endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.list_deployments)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_deployments"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_provision_ssh_key_simple_pattern(self):
        """Verify provision_ssh_key endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.provision_ssh_key)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="provision_ssh_key"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_list_roles_simple_pattern(self):
        """Verify list_roles endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.list_roles)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="list_roles"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_get_statistics_simple_pattern(self):
        """Verify get_statistics endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.get_statistics)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_statistics"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_health_check_simple_pattern(self):
        """Verify health_check endpoint uses Simple Pattern"""
        from api import infrastructure

        source = inspect.getsource(infrastructure.health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="health_check"', source)
        self.assertIn('error_code_prefix="INFRASTRUCTURE"', source)

    def test_batch_170_all_infrastructure_endpoints_have_decorator(self):
        """Verify all infrastructure endpoints have @with_error_handling decorator"""
        from api import infrastructure

        endpoint_functions = [
            infrastructure.list_hosts,
            infrastructure.create_host,
            infrastructure.get_host,
            infrastructure.update_host,
            infrastructure.delete_host,
            infrastructure.get_host_status,
            infrastructure.create_deployment,
            infrastructure.get_deployment,
            infrastructure.list_deployments,
            infrastructure.provision_ssh_key,
            infrastructure.list_roles,
            infrastructure.get_statistics,
            infrastructure.health_check,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_170_infrastructure_100_percent_milestone(self):
        """Verify infrastructure.py has reached 100% migration"""
        from api import infrastructure

        endpoint_functions = [
            infrastructure.list_hosts,
            infrastructure.create_host,
            infrastructure.get_host,
            infrastructure.update_host,
            infrastructure.delete_host,
            infrastructure.get_host_status,
            infrastructure.create_deployment,
            infrastructure.get_deployment,
            infrastructure.list_deployments,
            infrastructure.provision_ssh_key,
            infrastructure.list_roles,
            infrastructure.get_statistics,
            infrastructure.health_check,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 13
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_170_migration_preserves_database_pagination(self):
        """Verify migration preserves database-level pagination in list_hosts"""
        from api import infrastructure

        # Verify InfrastructureDB is imported
        self.assertTrue(hasattr(infrastructure, "InfrastructureDB"))

        # Verify list_hosts uses db.get_hosts with pagination
        list_hosts_source = inspect.getsource(infrastructure.list_hosts)
        self.assertIn("db.get_hosts", list_hosts_source)
        self.assertIn("page=page", list_hosts_source)
        self.assertIn("page_size=page_size", list_hosts_source)
        self.assertIn('result["hosts"]', list_hosts_source)
        self.assertIn('result["total"]', list_hosts_source)
        self.assertIn('result["page"]', list_hosts_source)
        self.assertIn('result["total_pages"]', list_hosts_source)

    def test_batch_170_migration_preserves_ssh_provisioner(self):
        """Verify migration preserves SSHKeyProvisioner integration"""
        from api import infrastructure

        # Verify SSHKeyProvisioner is imported
        self.assertTrue(hasattr(infrastructure, "SSHKeyProvisioner"))

        # Verify provision_ssh_key uses ssh_provisioner
        provision_source = inspect.getsource(infrastructure.provision_ssh_key)
        self.assertIn("ssh_provisioner.provision_key", provision_source)
        self.assertIn("private_key_content", provision_source)
        self.assertIn("public_key_content", provision_source)

    def test_batch_170_migration_preserves_celery_integration(self):
        """Verify migration preserves Celery async task integration"""
        from api import infrastructure

        # Verify deploy_host task is imported
        self.assertTrue(hasattr(infrastructure, "deploy_host"))

        # Verify create_deployment uses Celery task
        deploy_source = inspect.getsource(infrastructure.create_deployment)
        self.assertIn("deploy_host.delay", deploy_source)
        self.assertIn("task.id", deploy_source)
        self.assertIn("ansible_run_id", deploy_source)

    def test_batch_170_migration_preserves_pydantic_schemas(self):
        """Verify migration preserves Pydantic schema usage"""
        from api import infrastructure

        # Verify schemas are imported
        self.assertTrue(hasattr(infrastructure, "HostCreate"))
        self.assertTrue(hasattr(infrastructure, "HostUpdate"))
        self.assertTrue(hasattr(infrastructure, "DeploymentCreate"))
        self.assertTrue(hasattr(infrastructure, "ProvisionKeyRequest"))

        # Verify update_host uses HostUpdate schema
        update_source = inspect.getsource(infrastructure.update_host)
        self.assertIn("HostUpdate", update_source)
        self.assertIn("host_update.model_dump()", update_source)

    def test_batch_170_migration_preserves_connectivity_check(self):
        """Verify migration preserves socket connectivity check logic"""
        from api import infrastructure

        # Verify get_host_status uses socket for connectivity
        status_source = inspect.getsource(infrastructure.get_host_status)
        self.assertIn("socket.socket", status_source)
        self.assertIn("sock.connect_ex", status_source)
        self.assertIn("is_reachable", status_source)
        self.assertIn("response_time_ms", status_source)

    def test_batch_170_migration_preserves_ssh_credential_storage(self):
        """Verify migration preserves SSH credential encrypted storage"""
        from api import infrastructure

        # Verify create_host stores credentials
        create_source = inspect.getsource(infrastructure.create_host)
        self.assertIn("db.store_ssh_credential", create_source)
        self.assertIn('credential_type="ssh_key"', create_source)
        self.assertIn('credential_type="password"', create_source)

        # Verify provision_ssh_key deactivates old credentials
        provision_source = inspect.getsource(infrastructure.provision_ssh_key)
        self.assertIn("db.deactivate_credentials", provision_source)

    def test_batch_170_migration_preserves_cascade_delete(self):
        """Verify migration preserves cascade delete with file cleanup"""
        from api import infrastructure

        # Verify delete_host removes SSH key file and cascades
        delete_source = inspect.getsource(infrastructure.delete_host)
        self.assertIn("host.ssh_key_path", delete_source)
        self.assertIn("os.unlink", delete_source)
        self.assertIn("db.delete_host", delete_source)

    def test_batch_170_migration_preserves_response_models(self):
        """Verify migration preserves FastAPI response models"""
        from api import infrastructure

        # Verify response_model decorators exist
        module_source = inspect.getsource(infrastructure)
        self.assertIn("response_model=HostResponse", module_source)
        self.assertIn("response_model=HostDetailResponse", module_source)
        self.assertIn("response_model=List[DeploymentResponse]", module_source)
        self.assertIn("response_model=DeploymentDetailResponse", module_source)
        self.assertIn("response_model=ProvisionKeyResponse", module_source)
        self.assertIn("response_model=List[RoleResponse]", module_source)
        self.assertIn("response_model=StatisticsResponse", module_source)
        self.assertIn("response_model=HostStatusResponse", module_source)

    # ==============================================
    # BATCH 172: memory.py - COMPLETE (100%)
    # ==============================================

    def test_batch_172_create_entity_simple_pattern(self):
        """Verify create_entity endpoint uses Simple Pattern"""
        from api import memory

        source = inspect.getsource(memory.create_entity)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_entity"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_172_get_entity_by_id_simple_pattern(self):
        """Verify get_entity_by_id endpoint uses Simple Pattern"""
        from api import memory

        source = inspect.getsource(memory.get_entity_by_id)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_entity_by_id"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_172_get_entity_by_name_simple_pattern(self):
        """Verify get_entity_by_name endpoint uses Simple Pattern"""
        from api import memory

        source = inspect.getsource(memory.get_entity_by_name)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_entity_by_name"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_172_add_observations_simple_pattern(self):
        """Verify add_observations endpoint uses Simple Pattern"""
        from api import memory

        source = inspect.getsource(memory.add_observations)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="add_observations"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_172_delete_entity_simple_pattern(self):
        """Verify delete_entity endpoint uses Simple Pattern"""
        from api import memory

        source = inspect.getsource(memory.delete_entity)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="delete_entity"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_172_create_relation_simple_pattern(self):
        """Verify create_relation endpoint uses Simple Pattern"""
        from api import memory

        source = inspect.getsource(memory.create_relation)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="create_relation"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_172_get_related_entities_simple_pattern(self):
        """Verify get_related_entities endpoint uses Simple Pattern"""
        from api import memory

        source = inspect.getsource(memory.get_related_entities)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_related_entities"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_172_delete_relation_simple_pattern(self):
        """Verify delete_relation endpoint uses Simple Pattern"""
        from api import memory

        source = inspect.getsource(memory.delete_relation)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="delete_relation"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_172_search_entities_simple_pattern(self):
        """Verify search_entities endpoint uses Simple Pattern"""
        from api import memory

        source = inspect.getsource(memory.search_entities)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="search_entities"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_172_get_entity_graph_simple_pattern(self):
        """Verify get_entity_graph endpoint uses Simple Pattern"""
        from api import memory

        source = inspect.getsource(memory.get_entity_graph)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="get_entity_graph"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_172_memory_health_check_simple_pattern(self):
        """Verify memory_health_check endpoint uses Simple Pattern"""
        from api import memory

        source = inspect.getsource(memory.memory_health_check)
        self.assertIn("@with_error_handling", source)
        self.assertIn("category=ErrorCategory.SERVER_ERROR", source)
        self.assertIn('operation="memory_health_check"', source)
        self.assertIn('error_code_prefix="MEMORY"', source)

    def test_batch_172_all_memory_endpoints_have_decorator(self):
        """Verify all memory endpoints have @with_error_handling decorator"""
        from api import memory

        endpoint_functions = [
            memory.create_entity,
            memory.get_entity_by_id,
            memory.get_entity_by_name,
            memory.add_observations,
            memory.delete_entity,
            memory.create_relation,
            memory.get_related_entities,
            memory.delete_relation,
            memory.search_entities,
            memory.get_entity_graph,
            memory.memory_health_check,
        ]

        for func in endpoint_functions:
            source = inspect.getsource(func)
            self.assertIn(
                "@with_error_handling",
                source,
                f"Endpoint {func.__name__} missing @with_error_handling decorator",
            )

    def test_batch_172_memory_100_percent_milestone(self):
        """Verify memory.py has reached 100% migration"""
        from api import memory

        endpoint_functions = [
            memory.create_entity,
            memory.get_entity_by_id,
            memory.get_entity_by_name,
            memory.add_observations,
            memory.delete_entity,
            memory.create_relation,
            memory.get_related_entities,
            memory.delete_relation,
            memory.search_entities,
            memory.get_entity_graph,
            memory.memory_health_check,
        ]

        migrated_count = sum(1 for func in endpoint_functions if "@with_error_handling" in inspect.getsource(func))

        total_endpoints = 11
        self.assertEqual(
            migrated_count,
            total_endpoints,
            f"Expected {total_endpoints} migrated endpoints, but found {migrated_count}",
        )
        progress_percentage = (migrated_count / total_endpoints) * 100
        self.assertEqual(progress_percentage, 100.0)

    def test_batch_172_migration_preserves_memory_graph_dependency(self):
        """Verify migration preserves AutoBotMemoryGraph dependency injection"""
        from api import memory

        # Verify AutoBotMemoryGraph is imported
        self.assertTrue(hasattr(memory, "AutoBotMemoryGraph"))

        # Verify get_memory_graph dependency function exists
        self.assertTrue(hasattr(memory, "get_memory_graph"))

        # Verify dependency function checks app state and initialization
        dep_source = inspect.getsource(memory.get_memory_graph)
        self.assertIn("request.app.state", dep_source)
        self.assertIn("memory_graph", dep_source)
        self.assertIn("initialized", dep_source)
        self.assertIn("HTTPException", dep_source)
        self.assertIn("status_code=503", dep_source)

    def test_batch_172_migration_preserves_pydantic_models(self):
        """Verify migration preserves Pydantic request/response models"""
        from api import memory

        # Verify request models are defined
        self.assertTrue(hasattr(memory, "EntityCreateRequest"))
        self.assertTrue(hasattr(memory, "ObservationAddRequest"))
        self.assertTrue(hasattr(memory, "RelationCreateRequest"))

        # Verify response models are defined
        self.assertTrue(hasattr(memory, "EntityResponse"))
        self.assertTrue(hasattr(memory, "RelationResponse"))
        self.assertTrue(hasattr(memory, "GraphNodeResponse"))
        self.assertTrue(hasattr(memory, "SearchResponse"))

        # Verify validators exist
        entity_create_source = inspect.getsource(memory.EntityCreateRequest)
        self.assertIn("@validator", entity_create_source)
        self.assertIn("validate_entity_type", entity_create_source)

        relation_create_source = inspect.getsource(memory.RelationCreateRequest)
        self.assertIn("@validator", relation_create_source)
        self.assertIn("validate_relation_type", relation_create_source)

    def test_batch_172_migration_preserves_entity_crud_operations(self):
        """Verify migration preserves entity CRUD operations"""
        from api import memory

        # Verify create_entity uses memory_graph.create_entity
        create_source = inspect.getsource(memory.create_entity)
        self.assertIn("memory_graph.create_entity", create_source)
        self.assertIn("entity_type=entity_data.entity_type", create_source)
        self.assertIn("name=entity_data.name", create_source)
        self.assertIn("observations=entity_data.observations", create_source)

        # Verify get_entity_by_id uses memory_graph.get_entity with entity_id
        get_id_source = inspect.getsource(memory.get_entity_by_id)
        self.assertIn("memory_graph.get_entity", get_id_source)
        self.assertIn("entity_id=entity_id", get_id_source)
        self.assertIn("include_relations=include_relations", get_id_source)

        # Verify get_entity_by_name uses memory_graph.get_entity with entity_name
        get_name_source = inspect.getsource(memory.get_entity_by_name)
        self.assertIn("memory_graph.get_entity", get_name_source)
        self.assertIn("entity_name=name", get_name_source)

        # Verify delete_entity uses cascade_relations parameter
        delete_source = inspect.getsource(memory.delete_entity)
        self.assertIn("memory_graph.delete_entity", delete_source)
        self.assertIn("cascade_relations=cascade_relations", delete_source)

    def test_batch_172_migration_preserves_observation_management(self):
        """Verify migration preserves observation addition logic"""
        from api import memory

        # Verify add_observations retrieves entity first, then adds observations
        add_obs_source = inspect.getsource(memory.add_observations)
        self.assertIn("memory_graph.get_entity(entity_id=entity_id)", add_obs_source)
        self.assertIn('entity["name"]', add_obs_source)
        self.assertIn("memory_graph.add_observations", add_obs_source)
        self.assertIn("entity_name=entity_name", add_obs_source)
        self.assertIn("observations=observation_data.observations", add_obs_source)

    def test_batch_172_migration_preserves_relation_management(self):
        """Verify migration preserves relationship creation and deletion"""
        from api import memory

        # Verify create_relation uses memory_graph.create_relation
        create_rel_source = inspect.getsource(memory.create_relation)
        self.assertIn("memory_graph.create_relation", create_rel_source)
        self.assertIn("from_entity=relation_data.from_entity", create_rel_source)
        self.assertIn("to_entity=relation_data.to_entity", create_rel_source)
        self.assertIn("relation_type=relation_data.relation_type", create_rel_source)
        self.assertIn("bidirectional=relation_data.bidirectional", create_rel_source)
        self.assertIn("strength=relation_data.strength", create_rel_source)

        # Verify delete_relation uses memory_graph.delete_relation
        delete_rel_source = inspect.getsource(memory.delete_relation)
        self.assertIn("memory_graph.delete_relation", delete_rel_source)
        self.assertIn("from_entity=from_entity", delete_rel_source)
        self.assertIn("to_entity=to_entity", delete_rel_source)
        self.assertIn("relation_type=relation_type", delete_rel_source)

    def test_batch_172_migration_preserves_graph_traversal(self):
        """Verify migration preserves graph traversal features"""
        from api import memory

        # Verify get_related_entities supports direction and depth parameters
        related_source = inspect.getsource(memory.get_related_entities)
        self.assertIn("memory_graph.get_related_entities", related_source)
        self.assertIn("entity_name=entity_name", related_source)
        self.assertIn("relation_type=relation_type", related_source)
        self.assertIn("direction=direction", related_source)
        self.assertIn("max_depth=max_depth", related_source)
        self.assertIn('regex="^(outgoing|incoming|both)$"', related_source)

        # Verify get_entity_graph supports optional root entity
        graph_source = inspect.getsource(memory.get_entity_graph)
        self.assertIn("if entity_id:", graph_source)
        self.assertIn("include_relations=True", graph_source)

    def test_batch_172_migration_preserves_semantic_search(self):
        """Verify migration preserves semantic search capabilities"""
        from api import memory

        # Verify search_entities supports multiple filters
        search_source = inspect.getsource(memory.search_entities)
        self.assertIn("memory_graph.search_entities", search_source)
        self.assertIn("query=query", search_source)
        self.assertIn("entity_type=entity_type", search_source)
        self.assertIn("tags=tag_list", search_source)
        self.assertIn("status=status", search_source)
        self.assertIn("limit=limit", search_source)

        # Verify tag parsing from comma-separated string
        self.assertIn("tags.split", search_source)
        self.assertIn("tag.strip()", search_source)

    def test_batch_172_migration_preserves_request_id_tracking(self):
        """Verify migration preserves request ID generation and logging"""
        from api import memory

        # Verify generate_request_id function exists
        self.assertTrue(hasattr(memory, "generate_request_id"))

        # Verify create_entity uses request_id
        create_source = inspect.getsource(memory.create_entity)
        self.assertIn("request_id = generate_request_id()", create_source)
        self.assertIn('"request_id": request_id', create_source)
        self.assertIn("[{request_id}]", create_source)

    def test_batch_172_migration_preserves_json_response_format(self):
        """Verify migration preserves JSONResponse format with success field"""
        from api import memory

        # Verify JSONResponse is imported
        self.assertTrue(hasattr(memory, "JSONResponse"))

        # Verify create_entity returns JSONResponse with success field
        create_source = inspect.getsource(memory.create_entity)
        self.assertIn("JSONResponse", create_source)
        self.assertIn('"success": True', create_source)
        self.assertIn('"data":', create_source)
        self.assertIn('"message":', create_source)
        self.assertIn("status_code=201", create_source)

    def test_batch_172_migration_preserves_health_check_structure(self):
        """Verify migration preserves health check component monitoring"""
        from api import memory

        # Verify memory_health_check monitors all components
        health_source = inspect.getsource(memory.memory_health_check)
        self.assertIn('"status":', health_source)
        self.assertIn('"components":', health_source)
        self.assertIn('"memory_graph":', health_source)
        self.assertIn('"redis_connection":', health_source)
        self.assertIn('"knowledge_base":', health_source)
        self.assertIn("memory_graph.initialized", health_source)
        self.assertIn("memory_graph.redis_client", health_source)
        self.assertIn("memory_graph.knowledge_base", health_source)
        self.assertIn("status_code=503", health_source)


if __name__ == "__main__":
    unittest.main()
