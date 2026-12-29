# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Integration layer for Long-Running Operations Framework with AutoBot
==================================================================

This module provides seamless integration between the new long-running operations
framework and existing AutoBot components, including:

- Operation creation and progress broadcast for the routes in api/long_running_operations.py
- Redis integration for distributed operation tracking
- Migration utilities for existing timeout-sensitive operations
- Monitoring and alerting integration
"""

import asyncio
from typing import Any, Callable, Dict, List

from fastapi import WebSocket
from pydantic import BaseModel

from autobot_shared.async_compat import fire_and_forget, run_or_schedule
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.websocket import DROP_NS_LONG_RUNNING, DROP_REASON_CLIENT_SEND_FAILED
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.subprocess_reap import communicate_or_kill
from constants.threshold_constants import TimingConstants
from events.client_sender import CLIENT_SEND_TIMEOUT_S, WS_CLOSE_TRY_AGAIN_LATER, ClientSender
from utils.catalog_http_exceptions import raise_server_error, raise_validation_error

from .long_running_operations.progress_tracker import ALL_OPERATIONS
from .long_running_operations.views import operation_view
from .long_running_operations_framework import (
    LongRunningOperation,
    LongRunningOperationManager,
    OperationPriority,
    OperationStatus,
    OperationType,
)

logger = get_logger(__name__)

# Performance optimization: O(1) lookup for operation status checks (Issue #326)
FAILED_OPERATION_STATUSES = {OperationStatus.FAILED, OperationStatus.TIMEOUT}


# Pydantic models for API
class CreateOperationRequest(BaseModel):
    operation_type: str
    name: str
    description: str
    priority: str = "normal"
    estimated_items: int = 1
    context: Dict[str, Any] = {}
    execute_immediately: bool = False
    created_by: str | None = None  # #17017: whose operation this is


class OperationIntegrationManager:
    """Integration manager for long-running operations with AutoBot"""

    def __init__(self):
        """Initialize operation integration manager (Redis is the ``temp`` database)."""
        self.redis_client = None
        self.operation_manager = None
        #: operation id -> its viewers' senders, each with the socket it writes to.
        self.websocket_connections: Dict[str, Dict[ClientSender, WebSocket]] = {}

    async def initialize(self):
        """Initialize the integration manager (idempotent)."""
        if self.operation_manager is not None:
            return
        try:
            # bytes (#18553, #14187): a decoding client fails on a legacy pickled entry inside pipe.execute()
            self.redis_client = await get_async_redis_client("temp", decode_responses=False)
            if self.redis_client is None:
                raise ConnectionError("Redis 'temp' database unavailable")
            logger.info("Connected to Redis for operations management")
        except Exception as e:
            logger.warning("Failed to connect to Redis: %s, using in-memory storage", e)
            self.redis_client = None

        self.operation_manager = LongRunningOperationManager(self.redis_client)
        await self.operation_manager.start_background_processor()

        # Subscribe to progress updates for WebSocket broadcasting
        async def progress_callback(operation):
            """Broadcast progress updates to connected WebSocket clients."""
            await self._broadcast_progress_update(operation_view(operation))

        # Register callback for global progress updates
        await self.operation_manager.progress_tracker.subscribe_to_progress(ALL_OPERATIONS, progress_callback)

    async def shutdown(self):
        """Shutdown the integration manager"""
        if self.operation_manager:
            await self.operation_manager.stop_background_processor()

        if self.redis_client:
            await self.redis_client.close()

    async def _handle_create_operation(self, request: CreateOperationRequest) -> Dict[str, str]:
        """Handle create operation request."""
        try:
            operation_type = OperationType(request.operation_type.lower())
            priority = OperationPriority[request.priority.upper()]
            operation_function = self._get_operation_function(operation_type, request.context)
            operation_id = await self.operation_manager.create_operation(
                operation_type=operation_type,
                name=request.name,
                description=request.description,
                operation_function=operation_function,
                priority=priority,
                metadata=dict(request.context, estimated_items=request.estimated_items, created_by=request.created_by),
                execute_immediately=request.execute_immediately,
            )
            return {"operation_id": operation_id, "status": "created"}
        except ValueError as e:
            logger.warning("Operation creation validation error: %s", e)
            raise_validation_error("API_0001", "Invalid operation parameters")
        except Exception as e:
            logger.error("Failed to create operation: %s", e)
            raise_server_error("API_0003", "Internal server error")

    # Issue #321: Helper methods to reduce message chains (Law of Demeter)
    def get_all_operations(self) -> List[LongRunningOperation]:
        """Get all operations as a list, reducing operation_manager.operations.values() chain."""
        if self.operation_manager:
            return list(self.operation_manager.operations.values())
        return []

    def is_background_processor_running(self) -> bool:
        """Public accessor for the underlying background-processor state (#6921).

        Replaces direct reads of ``self.operation_manager._background_processor_task``
        from health probes / monitoring routes — the private attribute is owned
        by ``LongRunningOperationManager`` and shouldn't be coupled to other
        callers.
        """
        if self.operation_manager is None:
            return False
        return self.operation_manager.is_background_processor_running()

    async def list_operation_checkpoints(self, operation_id: str) -> List:
        """List checkpoints for operation, reducing checkpoint_manager.list_checkpoints chain."""
        if self.operation_manager and self.operation_manager.checkpoint_manager:
            return await self.operation_manager.checkpoint_manager.list_checkpoints(operation_id)
        return []

    def _get_operation_function(self, operation_type: OperationType, context: Dict[str, Any]):
        """Get the appropriate operation function based on type"""

        if operation_type == OperationType.CODEBASE_INDEXING:
            return self._codebase_indexing_wrapper(context)
        elif operation_type == OperationType.COMPREHENSIVE_TEST_SUITE:
            return self._test_suite_wrapper(context)
        elif operation_type == OperationType.CODE_ANALYSIS:
            return self._code_analysis_wrapper(context)
        elif operation_type == OperationType.KB_POPULATION:
            return self._kb_population_wrapper(context)
        else:
            raise ValueError(f"Unsupported operation type: {operation_type}")

    def _codebase_indexing_wrapper(self, context: Dict[str, Any]):
        """Wrapper for codebase indexing operations"""

        async def operation_func(exec_context):
            """Execute codebase indexing with progress updates."""
            from pathlib import Path

            from constants.path_constants import PATH
            from knowledge import get_knowledge_base

            codebase_path = context.get("codebase_path", str(PATH.PROJECT_ROOT))
            file_patterns = context.get("file_patterns", ["*.py", "*.js", "*.vue", "*.ts"])

            path = Path(codebase_path)
            # Issue #358 - avoid blocking
            if not await asyncio.to_thread(path.exists):
                raise ValueError(f"Codebase path does not exist: {codebase_path}")

            # Implementation would integrate with actual KnowledgeBase indexing
            # This is a placeholder that shows the integration pattern
            await exec_context.update_progress("Initializing indexing", 0, 1)

            # Simulate actual indexing work
            kb = await get_knowledge_base()  # raises RuntimeError when unavailable (D2)
            result = await kb.populate_from_codebase(
                codebase_path,
                patterns=file_patterns,
                progress_callback=lambda step, processed, total: exec_context.update_progress(step, processed, total),
            )

            return result

        return operation_func

    async def _collect_test_files(self, test_path: str, test_patterns: List[str]) -> List:
        """Collect test files matching the given patterns."""
        from pathlib import Path

        test_files = []
        for pattern in test_patterns:
            # Issue #358 - avoid blocking
            pattern_files = await asyncio.to_thread(lambda p=pattern: list(Path(test_path).rglob(p)))
            test_files.extend(pattern_files)
        return test_files

    async def _run_single_test(self, test_file) -> Dict[str, Any]:
        """Run a single test file and return the result."""
        try:
            process = await asyncio.create_subprocess_exec(
                *("python", "-m", "pytest", str(test_file), "-v"),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await communicate_or_kill(process, timeout=300)
            return {
                "file": str(test_file),
                "exit_code": process.returncode,
                "output": stdout.decode("utf-8"),
                "errors": stderr.decode("utf-8"),
            }
        except asyncio.TimeoutError:
            return {
                "file": str(test_file),
                "exit_code": -1,
                "error": "Test timed out",
            }

    def _calculate_test_success_rate(self, results: List[Dict[str, Any]]) -> float:
        """Calculate the success rate from test results."""
        if not results:
            return 0.0
        return len([r for r in results if r.get("exit_code") == 0]) / len(results) * 100

    def _test_suite_wrapper(self, context: Dict[str, Any]):
        """Wrapper for test suite operations"""

        async def operation_func(exec_context):
            """Execute test suite with progress tracking."""
            from constants.path_constants import PATH

            test_path = context.get("test_path", str(PATH.PROJECT_ROOT / "tests"))
            test_patterns = context.get("test_patterns", ["test_*.py"])

            await exec_context.update_progress("Starting test suite", 0, 1)

            test_files = await self._collect_test_files(test_path, test_patterns)

            results = []
            for i, test_file in enumerate(test_files):
                await exec_context.update_progress(f"Running {test_file.name}", i, len(test_files))
                result = await self._run_single_test(test_file)
                results.append(result)

            return {
                "total_tests": len(test_files),
                "results": results,
                "success_rate": self._calculate_test_success_rate(results),
            }

        return operation_func

    def _code_analysis_wrapper(self, context: Dict[str, Any]):
        """Wrapper for code analysis operations"""

        async def operation_func(exec_context):
            """Execute code analysis with progress tracking."""
            # Implementation would integrate with existing code analysis tools
            # This is a placeholder showing the pattern
            await exec_context.update_progress("Starting code analysis", 0, 1)

            # Simulate analysis
            await asyncio.sleep(TimingConstants.STANDARD_DELAY)

            return {"analysis": "placeholder"}

        return operation_func

    def _kb_population_wrapper(self, context: Dict[str, Any]):
        """Wrapper for knowledge base population operations"""

        async def operation_func(exec_context):
            """Execute knowledge base population with progress tracking."""
            # Implementation would integrate with KnowledgeBase
            await exec_context.update_progress("Starting KB population", 0, 1)

            # Simulate population
            await asyncio.sleep(TimingConstants.STANDARD_DELAY)

            return {"populated": "placeholder"}

        return operation_func

    def connect_viewer(self, operation_id: str, websocket: WebSocket) -> ClientSender:
        """A queued sender for *websocket*, told of this operation's progress until it is disconnected.

        The caller has already decided that this socket's user may see the operation.
        """

        async def on_drop(sender: ClientSender, reason: str) -> None:
            logger.warning("Dropping a progress viewer of operation %s: %s", operation_id, reason)
            self._forget_viewer(operation_id, sender)
            await self._close_viewer(websocket)

        sender = ClientSender(
            websocket.send_json,
            namespace=DROP_NS_LONG_RUNNING,
            failure_reason=DROP_REASON_CLIENT_SEND_FAILED,
            on_drop=on_drop,
        )
        self.websocket_connections.setdefault(operation_id, {})[sender] = websocket
        return sender

    async def disconnect_viewer(self, operation_id: str, sender: ClientSender) -> None:
        """Forget *sender* and stop its writer."""
        self._forget_viewer(operation_id, sender)
        await sender.aclose()

    def _forget_viewer(self, operation_id: str, sender: ClientSender) -> None:
        viewers = self.websocket_connections.get(operation_id, {})
        viewers.pop(sender, None)
        if not viewers:
            self.websocket_connections.pop(operation_id, None)

    @staticmethod
    async def _close_viewer(websocket: WebSocket) -> None:
        """Close a dropped viewer's socket, so its client knows to connect again."""
        try:
            await asyncio.wait_for(websocket.close(code=WS_CLOSE_TRY_AGAIN_LATER), CLIENT_SEND_TIMEOUT_S)
        except Exception as e:
            logger.debug("Closing a dropped progress viewer failed: %s", describe_failure(e))

    async def _broadcast_progress_update(self, progress_data: Dict[str, Any]) -> None:
        """Queue the update for each viewer of that operation; a slow viewer holds up nothing."""
        operation_id = progress_data["operation_id"]
        message = {"type": "progress_update", "data": progress_data}
        for sender, websocket in list(self.websocket_connections.get(operation_id, {}).items()):
            if not sender.enqueue(message):  # its queue is full: it has stopped reading
                self._forget_viewer(operation_id, sender)
                fire_and_forget(self._close_viewer(websocket), name="progress-viewer-close")


# Singleton instance for global access
operation_integration_manager = OperationIntegrationManager()


# Migration utilities for existing operations
class OperationMigrator:
    """Utility to migrate existing timeout-sensitive operations"""

    @staticmethod
    async def migrate_existing_operation(
        operation_name: str,
        operation_function: Callable,
        timeout_seconds: int,
        operation_type: OperationType = OperationType.CODE_ANALYSIS,
    ) -> str:
        """Migrate an existing operation to use the long-running framework"""

        # Calculate estimated items based on timeout
        estimated_items = max(1, timeout_seconds // 60)  # Rough estimate

        # Create operation
        operation_id = await operation_integration_manager.operation_manager.create_operation(
            operation_type=operation_type,
            name=f"Migrated: {operation_name}",
            description=f"Migrated operation with {timeout_seconds}s timeout",
            operation_function=operation_function,
            priority=OperationPriority.NORMAL,
            metadata={"estimated_items": estimated_items},  # #17017: create_operation takes no estimated_items
            execute_immediately=True,
        )

        return operation_id

    @staticmethod
    def wrap_existing_function_with_progress(original_function: Callable):
        """Wrap existing function to provide progress updates"""

        async def wrapped_function(context):
            """Wrapped function with progress tracking"""

            # If original function expects progress callback
            if hasattr(original_function, "__code__") and "progress_callback" in original_function.__code__.co_varnames:

                def progress_callback(step, processed, total=None):
                    return asyncio.create_task(context.update_progress(step, processed, total))

                return await original_function(progress_callback=progress_callback)
            else:
                # Simple wrapper without progress
                await context.update_progress("Processing", 0, 1)
                result = await original_function()
                await context.update_progress("Completed", 1, 1)
                return result

        return wrapped_function


# Decorator for easy migration of existing functions
def long_running_operation(
    operation_type: OperationType,
    name: str | None = None,
    estimated_items: int = 1,
    priority: OperationPriority = OperationPriority.NORMAL,
):
    """Decorator to convert regular functions into long-running operations"""

    def decorator(func):
        """Inner decorator that wraps function for long-running operation tracking."""

        async def wrapper(*args, **kwargs):
            """Wrapper that creates and executes the operation."""
            operation_name = name or func.__name__

            # Create wrapper function for the operation framework
            async def operation_func(context):
                """Operation function that executes the decorated function."""
                # Extract original function arguments
                return await func(*args, **kwargs)

            # Create and execute operation
            operation_id = await operation_integration_manager.operation_manager.create_operation(
                operation_type=operation_type,
                name=operation_name,
                description=f"Long-running operation: {operation_name}",
                operation_function=operation_func,
                priority=priority,
                estimated_items=estimated_items,
                execute_immediately=True,
            )

            return operation_id

        return wrapper

    return decorator


# Example usage
if __name__ == "__main__":

    async def example_integration():
        """Example of how to use the integration"""

        # Initialize
        await operation_integration_manager.initialize()

        try:
            # Example: Migrate existing codebase indexing
            @long_running_operation(
                OperationType.CODEBASE_INDEXING,
                name="Example Codebase Index",
                estimated_items=1000,
            )
            async def index_codebase():
                """Example decorated function for codebase indexing."""
                # Simulate existing function
                await asyncio.sleep(2)
                return {"indexed_files": 1000}

            # Run migrated operation
            operation_id = await index_codebase()
            logger.info("Started operation: %s", operation_id)

            # Monitor progress
            while True:
                operation = operation_integration_manager.operation_manager.get_operation(operation_id)
                # Check if operation reached terminal state (Issue #326)
                # Note: Using subset of TERMINAL_OPERATION_STATUSES
                # (excluding CANCELLED for this polling loop)
                if operation.status in {
                    OperationStatus.COMPLETED,
                    OperationStatus.FAILED,
                }:
                    break

                logger.info("Progress: %.1f%%", operation.progress.progress_percentage)
                await asyncio.sleep(1)

            logger.info("Operation completed!")

        finally:
            await operation_integration_manager.shutdown()

    # Run example
    run_or_schedule(example_integration())
