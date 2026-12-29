# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for Operation Timeout Integration - Issue #712."""

import inspect
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import APIRouter

from utils.long_running_operations_framework import (
    OperationPriority,
    OperationStatus,
    OperationType,
)
from utils.operation_timeout_integration import (
    CreateOperationRequest,
    OperationIntegrationManager,
    OperationMigrator,
    long_running_operation,
)


class TestPydanticModels:
    """Tests for Pydantic request/response models."""

    def test_create_operation_request(self):
        req = CreateOperationRequest(
            operation_type="code_analysis",
            name="Test Op",
            description="Test description",
        )
        assert req.operation_type == "code_analysis"
        assert req.name == "Test Op"
        assert req.priority == "normal"
        assert req.execute_immediately is False

    def test_create_operation_request_with_options(self):
        req = CreateOperationRequest(
            operation_type="codebase_indexing",
            name="Index",
            description="Full index",
            priority="high",
            estimated_items=1000,
            execute_immediately=True,
        )
        assert req.priority == "high"
        assert req.estimated_items == 1000
        assert req.execute_immediately is True


class TestOperationIntegrationManager:
    """Tests for OperationIntegrationManager class."""

    def test_init(self):
        manager = OperationIntegrationManager()
        assert manager.redis_client is None
        assert manager.operation_manager is None
        assert manager.websocket_connections == {}

    def test_the_manager_holds_no_router(self):
        """#24122: the operation routes are written once, in api/long_running_operations.py."""
        held = vars(OperationIntegrationManager()).values()
        assert [value for value in held if isinstance(value, APIRouter)] == []

    @pytest.mark.asyncio
    async def test_initialize_without_redis(self):
        manager = OperationIntegrationManager()
        with patch("utils.operation_timeout_integration.get_async_redis_client", new=AsyncMock(return_value=None)):
            await manager.initialize()
        assert manager.redis_client is None
        assert manager.operation_manager is not None

    @pytest.mark.asyncio
    async def test_initialize_uses_a_non_decoding_client_on_the_temp_db(self):
        """#18553/#14187: bytes from `temp`, so a legacy pickled entry cannot fail a pipeline batch."""
        manager = OperationIntegrationManager()
        client = AsyncMock()
        getter = AsyncMock(return_value=client)
        with patch("utils.operation_timeout_integration.get_async_redis_client", new=getter):
            await manager.initialize()
        getter.assert_awaited_once_with("temp", decode_responses=False)
        assert manager.redis_client is client

    @pytest.mark.asyncio
    async def test_shutdown(self):
        manager = OperationIntegrationManager()
        manager.operation_manager = MagicMock()
        manager.operation_manager.stop_background_processor = AsyncMock()
        manager.redis_client = AsyncMock()
        manager.redis_client.close = AsyncMock()
        await manager.shutdown()

    def test_get_all_operations_empty(self):
        manager = OperationIntegrationManager()
        manager.operation_manager = None
        assert manager.get_all_operations() == []

    def test_get_all_operations_with_manager(self):
        manager = OperationIntegrationManager()
        manager.operation_manager = MagicMock()
        mock_op = MagicMock()
        manager.operation_manager.operations = {"op1": mock_op}
        ops = manager.get_all_operations()
        assert len(ops) == 1

    @pytest.mark.asyncio
    async def test_list_operation_checkpoints_no_manager(self):
        manager = OperationIntegrationManager()
        manager.operation_manager = None
        result = await manager.list_operation_checkpoints("op-123")
        assert result == []


class TestOperationWrappers:
    """Tests for operation wrapper methods."""

    def test_get_operation_function_codebase_indexing(self):
        manager = OperationIntegrationManager()
        func = manager._get_operation_function(OperationType.CODEBASE_INDEXING, {"codebase_path": "/test"})
        assert callable(func)

    def test_get_operation_function_test_suite(self):
        manager = OperationIntegrationManager()
        func = manager._get_operation_function(OperationType.COMPREHENSIVE_TEST_SUITE, {"test_path": "/tests"})
        assert callable(func)

    def test_get_operation_function_code_analysis(self):
        manager = OperationIntegrationManager()
        func = manager._get_operation_function(OperationType.CODE_ANALYSIS, {})
        assert callable(func)

    def test_get_operation_function_kb_population(self):
        manager = OperationIntegrationManager()
        func = manager._get_operation_function(OperationType.KB_POPULATION, {})
        assert callable(func)

    def test_get_operation_function_invalid_type(self):
        manager = OperationIntegrationManager()
        with pytest.raises(ValueError):
            manager._get_operation_function(MagicMock(value="invalid"), {})

    @pytest.mark.asyncio
    async def test_collect_test_files(self):
        manager = OperationIntegrationManager()
        with patch("pathlib.Path.rglob") as mock_rglob:
            mock_rglob.return_value = []
            result = await manager._collect_test_files("/tests", ["test_*.py"])
            assert result == []

    def test_calculate_test_success_rate_empty(self):
        manager = OperationIntegrationManager()
        assert manager._calculate_test_success_rate([]) == 0.0

    def test_calculate_test_success_rate(self):
        manager = OperationIntegrationManager()
        results = [
            {"exit_code": 0},
            {"exit_code": 0},
            {"exit_code": 1},
        ]
        rate = manager._calculate_test_success_rate(results)
        assert abs(rate - 66.67) < 1


class TestOperationMigrator:
    """Tests for OperationMigrator class."""

    def test_wrap_existing_function_with_progress(self):
        async def original():
            return "result"

        wrapped = OperationMigrator.wrap_existing_function_with_progress(original)
        assert callable(wrapped)

    def test_wrap_function_with_progress_callback(self):
        async def original(progress_callback=None):
            if progress_callback:
                progress_callback("step", 1, 10)
            return "result"

        wrapped = OperationMigrator.wrap_existing_function_with_progress(original)
        assert callable(wrapped)


class TestLongRunningOperationDecorator:
    """Tests for long_running_operation decorator."""

    def test_decorator_creates_wrapper(self):
        @long_running_operation(
            OperationType.CODE_ANALYSIS,
            name="Test Analysis",
            estimated_items=100,
        )
        async def test_func():
            return "done"

        assert inspect.iscoroutinefunction(test_func)

    def test_decorator_with_priority(self):
        @long_running_operation(
            OperationType.CODEBASE_INDEXING,
            name="Priority Index",
            priority=OperationPriority.HIGH,
        )
        async def priority_func():
            return "indexed"

        assert inspect.iscoroutinefunction(priority_func)


class TestTerminalStatuses:
    """Tests for operation status constants."""

    def test_failed_statuses(self):
        from utils.operation_timeout_integration import FAILED_OPERATION_STATUSES

        assert OperationStatus.FAILED in FAILED_OPERATION_STATUSES
        assert OperationStatus.TIMEOUT in FAILED_OPERATION_STATUSES

    def test_terminal_statuses(self):
        from utils.long_running_operations.types import TERMINAL_OPERATION_STATUSES

        assert OperationStatus.COMPLETED in TERMINAL_OPERATION_STATUSES
        assert OperationStatus.FAILED in TERMINAL_OPERATION_STATUSES
        assert OperationStatus.CANCELLED in TERMINAL_OPERATION_STATUSES
