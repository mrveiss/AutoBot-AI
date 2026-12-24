# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Parallel Tool Executor

Executes tool calls with automatic parallelization based on dependency analysis.
Implements Cursor's "DEFAULT TO PARALLEL" pattern for 3-5x faster execution.
"""

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from autobot_shared.logging_manager import get_logger
from autobot_shared.tool_catalogue import ToolEffect, tools_with_all
from autobot_shared.tool_timeouts import (
    TOOL_CALL_TIMEOUT_MS,
    TOOL_GROUP_TIMEOUT_MS,
    clamp_group_timeout,
    tool_timeout_message,
)
from autobot_shared.tracing import tool_span
from code_intelligence.code_generation.diff import DiffGenerator
from constants.status_enums import TaskStatus
from constants.threshold_constants import BatchConfig, RetryConfig
from events.types import (
    ArtifactType,
    TaskArtifact,
    build_artifact,
    create_action_event,
    create_observation_event,
)
from security.content_firewall import ContentSource, get_content_firewall
from tools.parallel.analyzer import DependencyAnalyzer
from tools.parallel.types import ExecutionMetrics, ParallelToolCall

logger = get_logger(__name__)


# =============================================================================
# Artifact Capture (Issue #4094)
# =============================================================================

# Tools that mutate files — artifact capture is enabled for these
_FILE_MODIFYING_TOOLS: frozenset[str] = tools_with_all(ToolEffect.WRITE | ToolEffect.FILE_TARGET)

# Tools that produce test output
_TEST_RUNNER_TOOLS: frozenset[str] = frozenset({"run_tests", "execute_tests", "pytest", "run_pytest"})


@dataclass
class _ArtifactCapture:
    """Holds artifact capture state during tool execution. Issue #4094."""

    filepath: str | None = None


# =============================================================================
# Configuration
# =============================================================================


@dataclass
class ParallelExecutorConfig:
    """Parallel executor configuration.

    Issue #670: Uses centralized constants from threshold_constants.py
    """

    max_parallel_calls: int = BatchConfig.DEFAULT_CONCURRENCY  # 10
    per_call_timeout_ms: int = TOOL_CALL_TIMEOUT_MS  # #19729
    group_timeout_ms: int = TOOL_GROUP_TIMEOUT_MS  # #19729
    retry_failed: bool = True
    max_retries: int = RetryConfig.MIN_RETRIES  # 2
    collect_metrics: bool = True

    def __post_init__(self) -> None:
        """Hold the group-budget rule for directly constructed configs (#19900)."""
        clamped = clamp_group_timeout(self.per_call_timeout_ms, self.group_timeout_ms)
        if clamped != self.group_timeout_ms:
            logger.warning(
                "group_timeout_ms=%s is below per_call_timeout_ms=%s; raised to %s",
                self.group_timeout_ms,
                self.per_call_timeout_ms,
                clamped,
            )
            self.group_timeout_ms = clamped


# =============================================================================
# Execution Graph
# =============================================================================


@dataclass
class ExecutionGraph:
    """Dependency graph for parallel execution"""

    calls: dict[str, ParallelToolCall] = field(default_factory=dict)
    dependencies: dict[str, list[str]] = field(default_factory=dict)

    def add_call(self, call: ParallelToolCall) -> None:
        """Add a tool call to the graph"""
        self.calls[call.call_id] = call
        self.dependencies[call.call_id] = call.depends_on.copy()

    def get_ready_calls(self) -> list[ParallelToolCall]:
        """Get calls that are ready to execute (all dependencies satisfied).

        Issue #670: Uses TaskStatus enum for status comparisons.
        """
        completed = {call_id for call_id, call in self.calls.items() if call.status == TaskStatus.COMPLETED.value}

        ready = []
        for call_id, call in self.calls.items():
            if call.status != TaskStatus.PENDING.value:
                continue

            deps = self.dependencies.get(call_id, [])
            if all(dep_id in completed for dep_id in deps):
                ready.append(call)

        return ready

    def mark_completed(self, call_id: str, result: Any) -> None:
        """Mark a call as completed"""
        if call_id in self.calls:
            self.calls[call_id].status = TaskStatus.COMPLETED.value
            self.calls[call_id].result = result

    def mark_failed(self, call_id: str, error: str) -> None:
        """Mark a call as failed"""
        if call_id in self.calls:
            self.calls[call_id].status = TaskStatus.FAILED.value
            self.calls[call_id].error = error

    def get_failed_calls(self) -> list[ParallelToolCall]:
        """Get all failed calls"""
        return [c for c in self.calls.values() if c.status == TaskStatus.FAILED.value]

    def get_completed_calls(self) -> list[ParallelToolCall]:
        """Get all completed calls"""
        return [c for c in self.calls.values() if c.status == TaskStatus.COMPLETED.value]


# =============================================================================
# Parallel Executor
# =============================================================================


class ParallelToolExecutor:
    """Executes tool calls with automatic parallelization"""

    def __init__(
        self,
        tool_dispatcher: Callable[[str, dict], Awaitable[Any]],
        event_stream: Any | None = None,
        config: ParallelExecutorConfig | None = None,
    ):
        """
        Initialize the parallel executor.

        Args:
            tool_dispatcher: Async function that executes a tool by name and args
            event_stream: Optional event stream for publishing events
            config: Executor configuration
        """
        self.dispatch = tool_dispatcher
        self.event_stream = event_stream
        self.config = config or ParallelExecutorConfig()
        self.analyzer = DependencyAnalyzer()

    async def _execute_group(
        self,
        group: list[ParallelToolCall],
        group_idx: int,
        task_id: str | None,
        results: dict[str, Any],
        metrics: ExecutionMetrics,
    ) -> None:
        """Execute a single group of parallel tool calls."""
        group_id = f"group-{group_idx}"

        logger.debug(
            "Executing group %d with %d calls: %s",
            group_idx + 1,
            len(group),
            [c.tool_name for c in group],
        )

        for call in group:
            call.parallel_group_id = group_id

        if len(group) == 1:
            metrics.sequential_calls += 1

        semaphore = asyncio.Semaphore(self.config.max_parallel_calls)
        tasks = [self._execute_with_semaphore(call, task_id, semaphore) for call in group]

        try:
            group_results = await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True),
                timeout=self.config.group_timeout_ms / 1000,
            )
        except asyncio.TimeoutError:
            logger.error("Group %d timed out", group_idx)
            for call in group:
                if call.status == TaskStatus.RUNNING.value:
                    call.status = TaskStatus.FAILED.value
                    call.error = "Timeout"
                    results[call.call_id] = {"error": "Timeout"}
            return

        await self._process_group_results(group, group_results, task_id, results)

    async def _process_group_results(
        self,
        group: list[ParallelToolCall],
        group_results: list[Any],
        task_id: str | None,
        results: dict[str, Any],
    ) -> None:
        """Process results from a group execution."""
        for call, result in zip(group, group_results):
            if isinstance(result, Exception):
                call.status = TaskStatus.FAILED.value
                call.error = str(result)
                results[call.call_id] = {"error": str(result)}

                if self.config.retry_failed and not call.output_withheld:
                    retry_result = await self._retry_call(call, task_id)
                    if retry_result is not None:
                        results[call.call_id] = retry_result
            else:
                call.status = TaskStatus.COMPLETED.value
                call.result = result
                results[call.call_id] = result

    def _log_execution_metrics(
        self, metrics: ExecutionMetrics, tool_calls: list[ParallelToolCall], start_time: float
    ) -> None:
        """Calculate and log execution metrics."""
        total_time = (time.monotonic() - start_time) * 1000
        metrics.parallel_time_ms = total_time
        metrics.sequential_time_ms = sum(c.execution_time_ms for c in tool_calls)
        metrics.total_time_ms = total_time
        metrics.calculate_speedup()

        if self.config.collect_metrics:
            logger.info(
                "Parallel execution complete: %.1fms (sequential would be %.1fms, " "speedup: %.2fx)",
                metrics.parallel_time_ms,
                metrics.sequential_time_ms,
                metrics.speedup_factor,
            )

    async def execute_batch(
        self,
        tool_calls: list[ParallelToolCall],
        task_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Execute a batch of tool calls with automatic parallelization.

        Args:
            tool_calls: List of tool calls to execute
            task_id: Optional task ID for event tracking

        Returns:
            Dict mapping call_id to result
        """
        if not tool_calls:
            return {}

        start_time = time.monotonic()
        metrics = ExecutionMetrics(total_calls=len(tool_calls))

        self.analyzer.analyze_dependencies(tool_calls)
        groups = self.analyzer.get_parallel_groups(tool_calls)
        metrics.parallel_groups = len(groups)

        logger.info(
            "Executing %d tool calls in %d groups (max parallel: %d)",
            len(tool_calls),
            len(groups),
            self.config.max_parallel_calls,
        )

        results: dict[str, Any] = {}

        for group_idx, group in enumerate(groups):
            await self._execute_group(group, group_idx, task_id, results, metrics)

        self._log_execution_metrics(metrics, tool_calls, start_time)

        return results

    async def execute_single(
        self,
        call: ParallelToolCall,
        task_id: str | None = None,
    ) -> Any:
        """Execute a single tool call"""
        return await self._execute_single(call, task_id)

    async def _execute_with_semaphore(
        self,
        call: ParallelToolCall,
        task_id: str | None,
        semaphore: asyncio.Semaphore,
    ) -> Any:
        """Execute a single tool call with semaphore limiting"""
        async with semaphore:
            return await self._execute_single(call, task_id)

    async def _publish_action_event(self, call: ParallelToolCall, task_id: str | None) -> Any | None:
        """Publish ACTION event to event stream. Issue #620."""
        if not self.event_stream:
            return None

        action_event = create_action_event(
            tool_name=call.tool_name,
            arguments=call.arguments,
            task_id=task_id,
            is_parallel=call.parallel_group_id is not None,
            parallel_group_id=call.parallel_group_id,
            depends_on=call.depends_on,
        )
        action_event.content["tool_id"] = call.call_id
        await self.event_stream.publish(action_event)
        return action_event

    async def _execute_tool_with_timeout(self, call: ParallelToolCall) -> tuple[Any, bool, str | None]:
        """Execute tool dispatch with timeout handling. Issue #620."""
        try:
            result = await asyncio.wait_for(
                self.dispatch(call.tool_name, call.arguments),
                timeout=self.config.per_call_timeout_ms / 1000,
            )
            return result, True, None
        except asyncio.TimeoutError:
            error = tool_timeout_message(call.tool_name, self.config.per_call_timeout_ms)
            logger.warning(error)
            return None, False, error
        except Exception as e:
            logger.error("Tool %s failed: %s", call.tool_name, e)
            return None, False, "Tool execution failed"

    def _capture_pre_state(self, call: ParallelToolCall) -> _ArtifactCapture:
        """Extract file path from tool args for artifact capture. Issue #4094."""
        if call.tool_name not in _FILE_MODIFYING_TOOLS:
            return _ArtifactCapture()

        filepath = call.arguments.get("file_path") or call.arguments.get("path")
        return _ArtifactCapture(filepath=filepath)

    def _build_artifacts(
        self,
        call: ParallelToolCall,
        capture: _ArtifactCapture,
        result: Any,
    ) -> list[TaskArtifact]:
        """Build artifact data from execution result. Issue #4094."""
        artifacts: list[TaskArtifact] = []

        # --- file changes ---
        if call.tool_name in _FILE_MODIFYING_TOOLS and capture.filepath:
            change_type = (
                "deleted"
                if call.tool_name == "delete_file"
                else ("created" if call.tool_name == "create_file" else "modified")
            )
            artifacts.append(
                build_artifact(
                    ArtifactType.FILE_CHANGE,
                    f"{change_type}: {capture.filepath}",
                    label=f"File Change: {capture.filepath}",
                    file_path=capture.filepath,
                )
            )

            # --- code diffs ---
            # Only generate a diff if the tool result provides before/after content.
            if isinstance(result, dict):
                original = result.get("original") or result.get("before")
                modified = result.get("content") or result.get("after")
                if original is not None and modified is not None:
                    try:
                        diff_str = DiffGenerator.generate_diff(original, modified, filename=capture.filepath)
                        artifacts.append(
                            build_artifact(
                                ArtifactType.CODE_DIFF,
                                diff_str,
                                label=f"Code Diff: {capture.filepath}",
                                file_path=capture.filepath,
                            )
                        )
                    except Exception:
                        logger.exception(
                            "Diff generation failed for %s; skipping diff artifact",
                            capture.filepath,
                        )

        # --- test output ---
        if call.tool_name in _TEST_RUNNER_TOOLS:
            test_output = None
            if isinstance(result, dict):
                test_output = result.get("output") or result.get("stdout")
            elif isinstance(result, str):
                test_output = result

            if test_output:
                artifacts.append(
                    build_artifact(
                        ArtifactType.TEST_OUTPUT,
                        test_output,
                        label="Test Output",
                    )
                )

        return artifacts

    async def _publish_observation_event(
        self,
        action_event: Any,
        call: ParallelToolCall,
        success: bool,
        result: Any,
        error: str | None,
        execution_time: float,
        task_id: str | None,
        artifacts: list[TaskArtifact] | None = None,
    ) -> None:
        """Publish OBSERVATION event to event stream. Issue #620, #4094."""
        if not self.event_stream or not action_event:
            return

        observation_event = create_observation_event(
            action_id=action_event.event_id,
            tool_name=call.tool_name,
            success=success,
            result=result if success else None,
            error=error,
            execution_time_ms=execution_time,
            task_id=task_id,
            artifacts=artifacts or [],
        )
        await self.event_stream.publish(observation_event)

    async def _execute_single(
        self,
        call: ParallelToolCall,
        task_id: str | None,
    ) -> Any:
        """Execute a single tool call with event tracking."""
        call.status = TaskStatus.RUNNING.value
        call.output_withheld = False
        action_event = await self._publish_action_event(call, task_id)

        capture = self._capture_pre_state(call)  # Issue #4094: pre-execution snapshot

        start_time = time.monotonic()
        with tool_span(call.tool_name, retry_count=call.retry_count) as _tspan:
            result, success, error = await self._execute_tool_with_timeout(call)
            execution_time = (time.monotonic() - start_time) * 1000
            call.execution_time_ms = execution_time
            if _tspan is not None:
                try:
                    _tspan.set_attribute("tool.duration_ms", execution_time)
                    _tspan.set_attribute("tool.success", success)
                    if not success and error:
                        _tspan.set_attribute("tool.error", True)
                except Exception:
                    pass

        # #10552: inspect tool output through the content firewall before it reaches the model
        if success and result is not None:
            raw_str = result if isinstance(result, str) else str(result)
            verdict = await get_content_firewall().inspect(
                raw_str, source=ContentSource.STDOUT, task_id=task_id, context_label=call.tool_name
            )
            if verdict.blocked or verdict.escalated:
                success, call.output_withheld = False, True
                error = f"Tool output withheld by content firewall (risk={verdict.risk.value})"
                result = None
            elif isinstance(result, str):
                result = verdict.content

        # Issue #4094: build artifacts from result (synchronous, no I/O)
        artifacts = self._build_artifacts(call, capture, result)

        await self._publish_observation_event(
            action_event,
            call,
            success,
            result,
            error,
            execution_time,
            task_id,
            artifacts=artifacts,
        )

        if not success:
            raise RuntimeError(error)

        return result

    async def _retry_call(
        self,
        call: ParallelToolCall,
        task_id: str | None,
        retry_count: int = 0,
    ) -> Any | None:
        """Retry a failed call"""
        if retry_count >= self.config.max_retries:
            logger.warning(
                "Max retries (%d) reached for %s",
                self.config.max_retries,
                call.tool_name,
            )
            return None

        logger.info(
            "Retrying %s (attempt %d/%d)",
            call.tool_name,
            retry_count + 1,
            self.config.max_retries,
        )

        # Reset call status; bump retry_count so the next tool_span records it.
        call.status = TaskStatus.PENDING.value
        call.error = None
        call.retry_count = retry_count + 1

        try:
            result = await self._execute_single(call, task_id)
            call.status = TaskStatus.COMPLETED.value
            call.result = result
            return result
        except Exception as exc:
            if call.output_withheld:  # the tool ran: another attempt would repeat its side effects
                call.status, call.error = TaskStatus.FAILED.value, str(exc)
                return {"error": call.error}
            return await self._retry_call(call, task_id, retry_count + 1)


# =============================================================================
# Utility Functions
# =============================================================================


def create_tool_calls(
    tool_specs: list[dict],
) -> list[ParallelToolCall]:
    """
    Create ParallelToolCall objects from simple specifications.

    Args:
        tool_specs: List of {"tool_name": str, "arguments": dict} dicts

    Returns:
        List of ParallelToolCall objects
    """
    return [
        ParallelToolCall(
            tool_name=spec["tool_name"],
            arguments=spec.get("arguments", {}),
        )
        for spec in tool_specs
    ]


async def execute_tools_parallel(
    tool_specs: list[dict],
    dispatcher: Callable[[str, dict], Awaitable[Any]],
    task_id: str | None = None,
    event_stream: Any | None = None,
) -> dict[str, Any]:
    """
    Convenience function to execute tools in parallel.

    Args:
        tool_specs: List of {"tool_name": str, "arguments": dict} dicts
        dispatcher: Tool dispatch function
        task_id: Optional task ID
        event_stream: Optional event stream

    Returns:
        Dict mapping call IDs to results
    """
    calls = create_tool_calls(tool_specs)
    executor = ParallelToolExecutor(dispatcher, event_stream)
    return await executor.execute_batch(calls, task_id)
