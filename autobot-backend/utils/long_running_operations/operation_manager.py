# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Long-Running Operation Manager

Issue #381: Extracted from long_running_operations_framework.py god class refactoring.
Main manager for long-running operations with background processing.
"""

import asyncio
import inspect
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger
from constants.threshold_constants import TimingConstants

from .checkpoint_manager import OperationCheckpointManager
from .progress_tracker import OperationProgressTracker
from .types import (
    TERMINAL_OPERATION_STATUSES,
    LongRunningOperation,
    OperationCheckpoint,
    OperationPriority,
    OperationStatus,
    OperationType,
)

logger = get_logger(__name__)


@dataclass
class OperationExecutionContext:
    """Enhanced execution context provided to operation functions."""

    operation: LongRunningOperation
    progress_tracker: OperationProgressTracker
    checkpoint_manager: OperationCheckpointManager
    logger: logging.Logger

    async def update_progress(
        self,
        step: str,
        processed: int,
        total: int | None = None,
        metrics: Dict | None = None,
        message: str = "",
    ) -> None:
        """Update operation progress."""
        total_items = total if total is not None else self.operation.progress.total_items
        await self.progress_tracker.update_progress(
            self.operation,
            current_step=step,
            progress_percent=(processed / total_items * 100) if total_items > 0 else 0,
            items_processed=processed,
            total_items=total_items,
            details={"message": message, "metrics": metrics or {}},
        )

    async def save_checkpoint(
        self,
        intermediate_results: Dict[str, Any],
        next_step: str,
        context_data: Dict[str, Any] | None = None,
    ) -> str:
        """Save operation checkpoint."""
        timestamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
        checkpoint_id = f"chk_{self.operation.operation_id}_{timestamp}"
        await self.checkpoint_manager.save_checkpoint(
            operation_id=self.operation.operation_id,
            checkpoint_id=checkpoint_id,
            progress_percent=self.operation.progress.progress_percent,
            state_data={
                "intermediate_results": intermediate_results,
                "next_step": next_step,
                **(context_data or {}),
            },
            metadata={
                "operation_type": self.operation.operation_type.value,
                "operation_name": self.operation.name,
            },
        )
        return checkpoint_id

    def should_resume(self) -> bool:
        """Check if this is a resumed operation."""
        return "resume_checkpoint" in self.operation.metadata

    def get_resume_data(self) -> OperationCheckpoint | None:
        """Get resume checkpoint data."""
        return self.operation.metadata.get("resume_checkpoint")


class LongRunningOperationManager:
    """Main manager for long-running operations."""

    def __init__(self, redis_client=None):
        """Initialize operation manager with checkpoint and progress tracking."""
        self.redis_client = redis_client
        self.operations: Dict[str, LongRunningOperation] = {}
        self.checkpoint_manager = OperationCheckpointManager(redis_client)
        self.progress_tracker = OperationProgressTracker(redis_client)
        self.operation_tasks: Dict[str, asyncio.Task] = {}

        # Background task management
        self.background_queue: asyncio.Queue = asyncio.Queue()
        self.max_concurrent_operations = 3
        self.active_operations = 0

        # Lock for thread-safe access
        self._lock = asyncio.Lock()

        # Background processor
        self._background_processor_task = None

    async def start_background_processor(self) -> None:
        """Start the background operation processor."""
        if self._background_processor_task is None:
            self._background_processor_task = asyncio.create_task(self._background_processor())

    async def stop_background_processor(self) -> None:
        """Stop the background operation processor."""
        if self._background_processor_task:
            self._background_processor_task.cancel()
            try:
                await self._background_processor_task
            except asyncio.CancelledError:
                logger.debug("Background processor cancelled")
            self._background_processor_task = None

    def is_background_processor_running(self) -> bool:
        """Public accessor for the background processor state (#6921).

        Health probes and monitoring callers used to read the private
        ``_background_processor_task`` attribute directly. That coupled the
        probe to internal storage — a refactor renaming/removing the
        attribute would have made the probe AttributeError silently and the
        registry would have reported the otherwise-healthy module as
        ``status="down"``.
        """
        return self._background_processor_task is not None

    async def _background_processor(self) -> None:
        """Process background operations with concurrency control."""
        while True:
            try:
                # Wait for available slot
                while True:
                    async with self._lock:
                        if self.active_operations < self.max_concurrent_operations:
                            break
                    await asyncio.sleep(TimingConstants.STANDARD_DELAY)

                # Get next operation
                operation_id = await self.background_queue.get()

                async with self._lock:
                    operation = self.operations.get(operation_id)

                if operation and operation.status in (OperationStatus.QUEUED, OperationStatus.RESUMING):
                    async with self._lock:
                        self.active_operations += 1

                    task = asyncio.create_task(self._execute_operation_with_monitoring(operation))

                    async with self._lock:
                        self.operation_tasks[operation_id] = task

                    # Cleanup callback
                    def make_done_callback(manager):
                        async def decrement():
                            async with manager._lock:
                                manager.active_operations -= 1

                        def callback(t):
                            fire_and_forget(decrement(), name="operation-slot-release")

                        return callback

                    task.add_done_callback(make_done_callback(self))

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Background processor error: %s", e)
                await asyncio.sleep(TimingConstants.ERROR_RECOVERY_DELAY)

    async def create_operation(
        self,
        operation_type: OperationType,
        name: str,
        description: str,
        operation_function: Callable,
        priority: OperationPriority = OperationPriority.NORMAL,
        metadata: Dict[str, Any] | None = None,
        execute_immediately: bool = False,
    ) -> str:
        """Create a new long-running operation."""
        operation_id = str(uuid.uuid4())

        operation = LongRunningOperation(
            operation_id=operation_id,
            operation_type=operation_type,
            name=name,
            description=description,
            priority=priority,
            status=OperationStatus.QUEUED,
            metadata=metadata or {},
            _operation_function=operation_function,
        )

        async with self._lock:
            self.operations[operation_id] = operation

        if execute_immediately:
            await self.execute_operation(operation_id)
        else:
            await self.background_queue.put(operation_id)

        logger.info("Created operation %s: %s", operation_id, name)
        return operation_id

    async def execute_operation(self, operation_id: str) -> Any:
        """Execute operation immediately (not in background)."""
        async with self._lock:
            operation = self.operations.get(operation_id)
        if not operation:
            raise ValueError(f"Operation {operation_id} not found")

        return await self._execute_operation_with_monitoring(operation)

    async def _execute_operation_with_monitoring(self, operation: LongRunningOperation) -> Any:
        """Execute operation with monitoring and checkpoint support."""
        operation.start_execution()

        timeout_seconds = operation.get_timeout_seconds()
        checkpoint_interval = operation.get_checkpoint_interval()
        progress_interval = operation.get_progress_interval()

        logger.info(
            "Starting operation %s with %ds timeout",
            operation.operation_id,
            timeout_seconds,
        )

        checkpoint_task = None
        progress_task = None

        try:
            checkpoint_task, progress_task = self._start_periodic_tasks(
                operation, checkpoint_interval, progress_interval
            )

            result = await self._run_operation_with_timeout(operation, timeout_seconds)

            self._cancel_periodic_tasks(checkpoint_task, progress_task)
            await self._mark_operation_completed(operation, result)

            return result

        except asyncio.TimeoutError:
            operation.mark_timeout(timeout_seconds)
            await self.progress_tracker.notify_subscribers(operation)
            logger.warning("Operation %s timed out", operation.operation_id)
            raise

        except Exception as e:
            operation.mark_failed(str(e))
            await self.progress_tracker.notify_subscribers(operation)
            logger.error("Operation %s failed: %s", operation.operation_id, e)
            raise

        finally:
            async with self._lock:
                self.operation_tasks.pop(operation.operation_id, None)

    def _start_periodic_tasks(
        self,
        operation: LongRunningOperation,
        checkpoint_interval: float,
        progress_interval: float,
    ) -> tuple:
        """
        Start periodic checkpoint and progress tasks.

        Args:
            operation: The operation to monitor.
            checkpoint_interval: Interval for checkpoint saves.
            progress_interval: Interval for progress reports.

        Returns:
            Tuple of (checkpoint_task, progress_task).

        Issue #620.
        """
        checkpoint_task = asyncio.create_task(self._periodic_checkpoint(operation, checkpoint_interval))
        progress_task = asyncio.create_task(self._periodic_progress_report(operation, progress_interval))
        return checkpoint_task, progress_task

    def _cancel_periodic_tasks(self, checkpoint_task: asyncio.Task, progress_task: asyncio.Task) -> None:
        """
        Cancel periodic monitoring tasks.

        Args:
            checkpoint_task: The checkpoint task to cancel.
            progress_task: The progress task to cancel.

        Issue #620.
        """
        checkpoint_task.cancel()
        progress_task.cancel()

    async def _run_operation_with_timeout(self, operation: LongRunningOperation, timeout_seconds: int) -> Any:
        """
        Execute operation function with timeout.

        Args:
            operation: The operation to execute.
            timeout_seconds: Maximum execution time.

        Returns:
            Result from the operation function.

        Issue #620.
        """
        operation_function = operation.get_operation_function()

        context = OperationExecutionContext(
            operation=operation,
            progress_tracker=self.progress_tracker,
            checkpoint_manager=self.checkpoint_manager,
            logger=logger,
        )

        return await asyncio.wait_for(
            self._execute_with_context(operation_function, context),
            timeout=timeout_seconds,
        )

    async def _mark_operation_completed(self, operation: LongRunningOperation, result: Any) -> None:
        """
        Mark operation as completed and update progress.

        Args:
            operation: The completed operation.
            result: The operation result.

        Issue #620.
        """
        operation.mark_completed(result)

        await self.progress_tracker.update_progress(
            operation,
            "Completed",
            100.0,
            operation.progress.total_items,
            operation.progress.total_items,
        )

        logger.info("Operation %s completed successfully", operation.operation_id)

    async def _execute_with_context(self, operation_function: Callable, context: OperationExecutionContext) -> Any:
        """Execute operation function with context."""
        if inspect.iscoroutinefunction(operation_function):
            return await operation_function(context)
        else:
            return await asyncio.to_thread(operation_function, context)

    async def _periodic_checkpoint(self, operation: LongRunningOperation, interval: float) -> None:
        """Periodic checkpoint saving."""
        while True:
            try:
                await asyncio.sleep(interval)
                if operation.status == OperationStatus.RUNNING:
                    ts = int(datetime.now(tz=timezone.utc).timestamp())
                    checkpoint_id = f"periodic_{operation.operation_id}_{ts}"
                    await self.checkpoint_manager.save_checkpoint(
                        operation_id=operation.operation_id,
                        checkpoint_id=checkpoint_id,
                        progress_percent=operation.progress.progress_percent,
                        state_data={"step": operation.progress.current_step},
                    )
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning("Checkpoint save failed: %s", e)

    async def _periodic_progress_report(self, operation: LongRunningOperation, interval: float) -> None:
        """Periodic progress reporting."""
        while True:
            try:
                await asyncio.sleep(interval)
                if operation.status == OperationStatus.RUNNING:
                    logger.info(
                        "Operation %s: %.1f%% (%d/%d) - %s",
                        operation.operation_id,
                        operation.progress.progress_percent,
                        operation.progress.items_processed,
                        operation.progress.total_items,
                        operation.progress.current_step,
                    )
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning("Progress report failed: %s", e)

    async def resume_operation(self, checkpoint_id: str) -> str:
        """Resume operation from checkpoint."""
        checkpoint = await self.checkpoint_manager.load_checkpoint(checkpoint_id)
        if not checkpoint:
            raise ValueError(f"Checkpoint {checkpoint_id} not found")

        async with self._lock:
            original_operation = self.operations.get(checkpoint.operation_id)
        if not original_operation:
            raise ValueError(f"Original operation {checkpoint.operation_id} not found")

        new_operation_id = str(uuid.uuid4())

        resumed_operation = LongRunningOperation(
            operation_id=new_operation_id,
            operation_type=original_operation.operation_type,
            name=f"Resumed: {original_operation.name}",
            description=f"Resumed from checkpoint {checkpoint_id}",
            priority=original_operation.priority,
            status=OperationStatus.RESUMING,
            metadata={
                **original_operation.metadata,
                "resume_checkpoint": checkpoint,
            },
            _operation_function=original_operation.get_operation_function(),
        )

        # Restore progress
        resumed_operation.progress.progress_percent = checkpoint.progress_percent

        async with self._lock:
            self.operations[new_operation_id] = resumed_operation

        logger.info(
            "Resuming operation from checkpoint %s as %s",
            checkpoint_id,
            new_operation_id,
        )

        await self.background_queue.put(new_operation_id)
        return new_operation_id

    async def get_operation(self, operation_id: str) -> LongRunningOperation | None:
        """Get operation by ID."""
        async with self._lock:
            return self.operations.get(operation_id)

    async def list_operations(
        self,
        status_filter: OperationStatus | None = None,
        operation_type_filter: OperationType | None = None,
    ) -> List[LongRunningOperation]:
        """List operations with optional filtering."""
        async with self._lock:
            operations = list(self.operations.values())

        if status_filter:
            operations = [op for op in operations if op.status == status_filter]

        if operation_type_filter:
            operations = [op for op in operations if op.operation_type == operation_type_filter]

        operations.sort(key=lambda x: (x.priority.value, x.created_at), reverse=True)
        return operations

    async def cancel_operation(self, operation_id: str) -> bool:
        """Cancel a queued or running operation; False for an unknown one or one that has ended."""
        async with self._lock:
            operation = self.operations.get(operation_id)
            if not operation or operation.status in TERMINAL_OPERATION_STATUSES:
                return False

            task = self.operation_tasks.get(operation_id)
            if task:
                task.cancel()
                del self.operation_tasks[operation_id]

        operation.mark_cancelled()
        await self.progress_tracker.notify_subscribers(operation)
        logger.info("Cancelled operation %s", operation_id)
        return True
