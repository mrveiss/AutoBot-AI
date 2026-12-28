# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Step Executor Agent

Executes a single task/step and provides explanations.
Handles streaming output for long-running commands (like nmap).

Flow for each step:
1. Validate command safety
2. Generate Part 1 explanation (what the command does)
3. Execute the command in PTY terminal (visible to user)
4. Stream output in real-time
5. Generate Part 2 explanation (what the output shows)

Security: Commands are validated against dangerous patterns before execution.
Execution: Uses PTY integration for commands to appear in user's terminal.
"""

import time
import uuid
from datetime import datetime, timezone
from typing import AsyncGenerator, Tuple

from autobot_shared.env_utils import env_int
from autobot_shared.http_refusal import refusal_text_keeping_public_reason
from autobot_shared.logging_manager import get_logger
from security.command_patterns import check_dangerous_patterns, is_safe_command
from services import pty_command
from services.agent_terminal.session_workspace import WorkspaceUnavailable, conversation_workspace, shell_in_workspace
from services.agent_terminal.workspace_fence import tracked_run
from services.command_line_risk import rule_refusal, rule_refusal_message
from utils.command_utils import execute_shell_command_streaming

from .command_explanation_service import (
    CommandExplanationService,
    get_command_explanation_service,
)
from .types import (
    AgentTask,
    CommandExplanation,
    OutputExplanation,
    OverseerStepStatus,
    StepChunk,
    StepRunResult,
)

# Import PTY manager for terminal integration
try:
    from services.simple_pty import simple_pty_manager

    PTY_AVAILABLE = True
except ImportError:
    simple_pty_manager = None
    PTY_AVAILABLE = False

logger = get_logger(__name__)

# Issue #765: DANGEROUS_PATTERNS and SAFE_COMMANDS now imported from
# src.security.command_patterns for centralized security pattern management

#: Seconds a step command may run in the user's terminal before it is interrupted (#17078).
_OVERSEER_COMMAND_TIMEOUT_S = env_int("AUTOBOT_OVERSEER_COMMAND_TIMEOUT_S", 60)


def _build_no_command_result(task: "AgentTask", execution_time: float) -> StepRunResult:
    """
    Build StepRunResult for steps with no command to execute.

    Issue #665: Extracted from execute_step to reduce function length.
    """
    return StepRunResult(
        task_id=task.task_id,
        step_number=task.step_number,
        total_steps=task.total_steps,
        status=OverseerStepStatus.COMPLETED,
        command=None,
        command_explanation=None,
        output="No command to execute for this step.",
        output_explanation=OutputExplanation(
            summary="This step did not require command execution.",
            key_findings=[task.description],
        ),
        execution_time=execution_time,
    )


def _build_blocked_command_result(task: "AgentTask", safety_reason: str | None, execution_time: float) -> StepRunResult:
    """
    Build StepRunResult for commands blocked by security validation.

    Issue #665: Extracted from execute_step to reduce function length.
    """
    return StepRunResult(
        task_id=task.task_id,
        step_number=task.step_number,
        total_steps=task.total_steps,
        status=OverseerStepStatus.FAILED,
        command=task.command,
        command_explanation=None,
        output=f"Command blocked: {safety_reason}",
        output_explanation=OutputExplanation(
            summary="This command was blocked for security reasons.",
            key_findings=[safety_reason or "Dangerous operation detected"],
        ),
        return_code=-1,
        execution_time=execution_time,
        error=safety_reason,
    )


def _build_execution_error_result(task: "AgentTask", error: Exception, execution_time: float) -> StepRunResult:
    """
    Build StepRunResult for command execution failures.

    Issue #665: Extracted from execute_step to reduce function length.
    """
    return StepRunResult(
        task_id=task.task_id,
        step_number=task.step_number,
        total_steps=task.total_steps,
        status=OverseerStepStatus.FAILED,
        command=task.command,
        command_explanation=None,
        output=f"Error: {error}",
        output_explanation=None,
        return_code=-1,
        execution_time=execution_time,
        error=str(error),
    )


class StepExecutorAgent:
    """
    Executes a single task and provides two-part explanations.

    Handles:
    - Command explanation generation (Part 1)
    - Command execution in PTY terminal (visible to user)
    - Output explanation generation (Part 2)
    """

    def __init__(
        self,
        session_id: str,
        pty_session_id: str | None = None,
        explanation_service: CommandExplanationService | None = None,
        chat_history_manager=None,
        caller: str | None = None,
    ):
        """
        Initialize the StepExecutorAgent.

        Args:
            session_id: The chat session ID (conversation_id)
            pty_session_id: PTY session ID for terminal execution (usually same as session_id)
            explanation_service: Optional custom explanation service
        """
        self.session_id = session_id
        # PTY session ID is usually the conversation_id
        self.pty_session_id = pty_session_id or session_id
        self.explanation_service = explanation_service or get_command_explanation_service()
        self._command_executor = None
        self.chat_history_manager = chat_history_manager
        self.caller = caller
        self.workspace_holder = f"overseer:{session_id}:{uuid.uuid4().hex}"  # one hold per socket, never shared

    def _validate_command(self, command: str) -> Tuple[bool, str | None]:
        """
        Validate a command for safety before execution.

        Issue #765: Uses centralized patterns from security.command_patterns.

        Args:
            command: The shell command to validate

        Returns:
            Tuple of (is_safe, reason_if_unsafe)
        """
        if not command or not command.strip():
            return False, "Empty command"

        if refusal := rule_refusal(command):  # the permission rules, shared with the terminal (#17852)
            return False, rule_refusal_message(refusal)

        base_cmd = command.split()[0].split("/")[-1]  # Handle full paths like /usr/bin/ls

        # Check against dangerous patterns using centralized function (Issue #765)
        dangerous_matches = check_dangerous_patterns(command)
        if dangerous_matches:
            # Return the first match's description
            reason = dangerous_matches[0][0]
            logger.warning(
                "[StepExecutor] BLOCKED dangerous command: %s (reason: %s)",
                command[:50],
                reason,
            )
            return False, f"Blocked for security: {reason}"

        # Check if base command is in safe list using centralized function (Issue #765)
        if not is_safe_command(base_cmd):
            # Log but allow - user can decide
            logger.info(
                "[StepExecutor] Command '%s' not in safe list, proceeding with caution",
                base_cmd,
            )

        return True, None

    async def _get_command_executor(self):
        """Get or create the command executor."""
        if self._command_executor is None:
            try:
                from services.agent_terminal.command_executor import CommandExecutor

                self._command_executor = CommandExecutor()
            except ImportError:
                logger.warning("CommandExecutor not available, using subprocess fallback")
                self._command_executor = None
        return self._command_executor

    async def _execute_and_stream_command(self, task: AgentTask) -> AsyncGenerator[StepChunk, None]:
        """
        Execute command and stream output chunks.

        Issue #665: Extracted from execute_step to reduce function length.

        Args:
            task: The task containing the command to execute

        Yields:
            StepChunk objects during execution
        """
        # Notify that execution is starting
        yield StepChunk(
            task_id=task.task_id,
            step_number=task.step_number,
            chunk_type="execution_start",
            content=f"Executing: {task.command}",
            is_final=False,
        )

        async for chunk in self._execute_command_streaming(task.command):
            yield chunk

    async def _generate_explanations_for_result(
        self, task: AgentTask, full_output: str, return_code: int
    ) -> tuple[CommandExplanation, OutputExplanation]:
        """
        Generate both command and output explanations after execution.

        Issue #665: Extracted from execute_step to reduce function length.

        Args:
            task: The task that was executed
            full_output: The complete output from command execution
            return_code: The command's return code

        Returns:
            Tuple of (command_explanation, output_explanation)
        """
        # Notify that we're generating explanations
        task.status = OverseerStepStatus.EXPLAINING

        # Generate BOTH explanations AFTER execution
        command_explanation = await self._generate_command_explanation(task.command)
        output_explanation = await self._generate_output_explanation(task.command, full_output, return_code)

        return command_explanation, output_explanation

    def _extract_return_code_from_chunk(self, chunk: StepChunk, current_code: int) -> int:
        """
        Extract return code from a final chunk if available.

        Issue #665: Extracted from execute_step to reduce inline complexity.

        Args:
            chunk: The stream chunk to check
            current_code: Current return code value

        Returns:
            Updated return code
        """
        if chunk.is_final and chunk.chunk_type == "return_code":
            try:
                return int(chunk.content)
            except ValueError:
                pass
        return current_code

    def _create_explaining_notification(self, task: AgentTask) -> StepChunk:
        """
        Create a notification chunk for explanation phase.

        Issue #665: Extracted from execute_step to reduce function length.

        Args:
            task: The task being executed

        Returns:
            StepChunk for explaining notification
        """
        return StepChunk(
            task_id=task.task_id,
            step_number=task.step_number,
            chunk_type="explaining",
            content="Generating explanations...",
            is_final=False,
        )

    def _initialize_step_execution(self, task: AgentTask) -> float:
        """
        Initialize step execution by setting status and logging.

        Issue #620: Extracted from execute_step to reduce function length.

        Args:
            task: The task to initialize

        Returns:
            Start time for execution timing
        """
        start_time = time.time()
        task.status = OverseerStepStatus.RUNNING
        task.started_at = datetime.now(tz=timezone.utc)

        logger.info(
            "[StepExecutor] Starting step %d/%d: %s",
            task.step_number,
            task.total_steps,
            task.description,
        )
        return start_time

    async def _handle_command_validation(self, task: AgentTask, start_time: float) -> StepRunResult | None:
        """
        Validate command safety and return error result if unsafe.

        Issue #620: Extracted from execute_step to reduce function length.

        Args:
            task: The task containing the command to validate
            start_time: Execution start time for timing

        Returns:
            StepRunResult if command is blocked, None if safe to proceed
        """
        is_safe, safety_reason = self._validate_command(task.command)
        if not is_safe:
            task.status = OverseerStepStatus.FAILED
            task.error = safety_reason
            return _build_blocked_command_result(task, safety_reason, time.time() - start_time)
        return None

    async def _execute_command_phase(self, task: AgentTask) -> tuple[list[str], int, Exception | None]:
        """
        Execute command phase and collect streaming output.

        Issue #620: Extracted from execute_step to reduce function length.

        Args:
            task: The task containing the command to execute

        Returns:
            Tuple of (output_buffer, return_code, error_if_any)
        """
        task.status = OverseerStepStatus.STREAMING
        output_buffer = []
        return_code = 0

        try:
            async for chunk in self._execute_and_stream_command(task):
                if chunk.chunk_type == "error":  # a refusal or failed write ran nothing: a failed step
                    raise RuntimeError(chunk.content)
                output_buffer.append(chunk.content)
                return_code = self._extract_return_code_from_chunk(chunk, return_code)
        except Exception as e:
            logger.error("[StepExecutor] Command execution failed: %s", e)
            task.status = OverseerStepStatus.FAILED
            task.error = str(e)
            return output_buffer, return_code, e

        return output_buffer, return_code, None

    def _log_step_completion(self, task: AgentTask, start_time: float) -> None:
        """
        Log step completion with timing information.

        Issue #620: Extracted from execute_step to reduce function length.

        Args:
            task: The completed task
            start_time: Execution start time for calculating duration
        """
        logger.info(
            "[StepExecutor] Completed step %d/%d in %.2fs",
            task.step_number,
            task.total_steps,
            time.time() - start_time,
        )

    async def _build_final_step_result(
        self,
        task: AgentTask,
        full_output: str,
        return_code: int,
        command_explanation: CommandExplanation,
        output_explanation: OutputExplanation,
        start_time: float,
    ) -> StepRunResult:
        """
        Build the final StepRunResult with all explanations.

        Issue #665: Extracted from execute_step to reduce function length.

        Args:
            task: The completed task
            full_output: The complete output from execution
            return_code: The command's return code
            command_explanation: The generated command explanation
            output_explanation: The generated output explanation
            start_time: The execution start time for calculating duration

        Returns:
            Complete StepRunResult with all data
        """
        task.status = OverseerStepStatus.COMPLETED
        task.completed_at = datetime.now(tz=timezone.utc)

        return StepRunResult(
            task_id=task.task_id,
            step_number=task.step_number,
            total_steps=task.total_steps,
            status=OverseerStepStatus.COMPLETED,
            command=task.command,
            command_explanation=command_explanation,
            output=full_output,
            output_explanation=output_explanation,
            return_code=return_code,
            execution_time=time.time() - start_time,
            is_streaming=True,
            stream_complete=True,
        )

    async def execute_step(self, task: AgentTask) -> AsyncGenerator[StepChunk | StepRunResult, None]:
        """
        Execute a single step with streaming output and explanations.

        Issue #620: Refactored using Extract Method pattern to reduce from 83 to 47 lines.

        Yields:
            StepChunk objects during command execution
            StepRunResult when complete (with explanations)
        """
        start_time = self._initialize_step_execution(task)

        # Handle no-command case (Issue #620: uses helper)
        if not task.command:
            yield _build_no_command_result(task, time.time() - start_time)
            return

        # Security validation (Issue #620: uses helper)
        blocked_result = await self._handle_command_validation(task, start_time)
        if blocked_result:
            yield blocked_result
            return

        # Phase 1: Execute command with streaming (Issue #620: uses helper)
        output_buffer, return_code, error = await self._execute_command_phase(task)
        if error:
            yield _build_execution_error_result(task, error, time.time() - start_time)
            return

        # Phase 2: Generate explanations (Issue #620: uses helpers)
        full_output = "".join(output_buffer)
        yield self._create_explaining_notification(task)

        (
            command_explanation,
            output_explanation,
        ) = await self._generate_explanations_for_result(task, full_output, return_code)

        # Build and yield final result (Issue #620: uses helper)
        result = await self._build_final_step_result(
            task,
            full_output,
            return_code,
            command_explanation,
            output_explanation,
            start_time,
        )
        yield result

        self._log_step_completion(task, start_time)

    async def _generate_command_explanation(self, command: str) -> CommandExplanation:
        """Generate Part 1: Command explanation."""
        try:
            return await self.explanation_service.explain_command(command)
        except Exception as e:
            logger.error("Failed to generate command explanation: %s", e)
            from .types import CommandBreakdownPart

            return CommandExplanation(
                summary=f"Executing: {command}",
                breakdown=[
                    CommandBreakdownPart(
                        part=command.split()[0] if command else "unknown",
                        explanation="Command",
                    )
                ],
            )

    async def _generate_output_explanation(self, command: str, output: str, return_code: int) -> OutputExplanation:
        """Generate Part 2: Output explanation."""
        try:
            return await self.explanation_service.explain_output(command, output, return_code)
        except Exception as e:
            logger.error("Failed to generate output explanation: %s", e)
            return OutputExplanation(
                summary=("Command completed." if return_code == 0 else f"Command exited with code {return_code}."),
                key_findings=["See output above for details."],
            )

    def _live_pty(self, workspace_dir: str):
        """The step's PTY, started in the chat's workspace (#23105); None when no PTY is available."""
        if not PTY_AVAILABLE or not simple_pty_manager:
            return None
        return shell_in_workspace(self.pty_session_id, workspace_dir, simple_pty_manager, self.workspace_holder)

    async def _stream_pty_execution(self, pty, command: str, task_id: str) -> AsyncGenerator[StepChunk, None]:
        """
        Run *command* in the step's PTY and stream its status, output and return code.

        Output and exit code come from the PTY's own transcript (#17078): chat
        history holds agent output under ``agent_terminal`` and only after the
        fact, and the old ``__AUTOBOT_EXIT__=`` marker could be printed by the
        command itself. A command that times out is interrupted and reported with
        return code 124, never as a success.
        """
        yield StepChunk(task_id, 0, "pty_execution", f"Executing: {command}", is_final=False)
        marker, start = pty_command.new_marker(), pty.transcript_position()
        if not pty.write_input(pty_command.typed_input(command, marker)):
            yield StepChunk(task_id, 0, "error", "Failed to write command to PTY", is_final=True)
            return
        exit_code, timed_out = await pty_command.interrupting_on_cancel(
            pty,
            pty_command.await_exit_code(
                pty, start, marker, _OVERSEER_COMMAND_TIMEOUT_S, lambda: pty_command.interrupt(pty)
            ),
        )
        output = pty_command.output_since(pty, start, command, marker)
        if timed_out:
            exit_code = pty_command.TIMED_OUT_RETURN_CODE
            output += f"\n[timed out after {_OVERSEER_COMMAND_TIMEOUT_S}s and interrupted]"
        elif exit_code is None:
            exit_code, output = 1, output + "\n[the shell ended before the command reported an exit code]"
        yield StepChunk(task_id, 0, "stdout", output.strip(), is_final=False)
        yield StepChunk(task_id, 0, "return_code", str(exit_code), is_final=True)

    async def _execute_command_streaming(self, command: str) -> AsyncGenerator[StepChunk, None]:
        """
        Execute a command in PTY terminal and stream output.

        Uses PTY integration so commands appear in user's terminal; output and
        exit code are read from the PTY itself (#17078).
        """
        logger.info("[StepExecutor] Executing command in PTY: %s", command[:100])
        task_id = f"exec_{self.pty_session_id}_{int(time.time())}"
        try:
            workspace_dir = await conversation_workspace(
                self.chat_history_manager, self.session_id, self.caller, self.workspace_holder
            )
        except WorkspaceUnavailable as exc:
            refusal = refusal_text_keeping_public_reason(exc, "command not run")
            yield StepChunk(task_id, 0, "error", refusal, is_final=True)
            return
        pty = self._live_pty(workspace_dir)
        if pty is not None:
            async for chunk in self._stream_pty_execution(pty, command, task_id):
                yield chunk
            return
        logger.info("[StepExecutor] Using subprocess fallback for: %s", command[:50])
        async for chunk in self._execute_subprocess_streaming(command, task_id, workspace_dir):
            yield chunk

    async def _execute_subprocess_streaming(
        self, command: str, task_id: str, cwd: str
    ) -> AsyncGenerator[StepChunk, None]:
        """
        Fallback: Execute command via subprocess (output won't appear in terminal UI).

        Issue #751: Uses centralized execute_shell_command_streaming from command_utils.
        """
        try:
            with tracked_run(self.workspace_holder):  # a fence of this hold cancels it, killing the group (#23221)
                async for base_chunk in execute_shell_command_streaming(command, cwd=cwd):
                    # Convert BaseStreamChunk to local StepChunk with task context
                    yield StepChunk(task_id, 0, base_chunk.chunk_type, base_chunk.content, is_final=base_chunk.is_final)

        except Exception as e:
            logger.error("[StepExecutor] Subprocess error: %s", e)
            yield StepChunk(
                task_id="error",
                step_number=0,
                chunk_type="error",
                content=str(e),
                is_final=True,
            )

    async def _collect_stream(self, stream: AsyncGenerator[StepChunk, None]) -> list:
        """Collect all chunks from a stream into a list."""
        chunks = []
        async for chunk in stream:
            chunks.append(chunk)
        return chunks

    async def execute_simple(self, command: str) -> StepRunResult:
        """
        Execute a single command directly (non-streaming, for simple commands).

        Args:
            command: The command to execute

        Returns:
            StepRunResult with explanations
        """
        # Create a temporary task
        task = AgentTask(
            task_id=f"simple_{id(command)}",
            step_number=1,
            total_steps=1,
            description=f"Execute: {command}",
            command=command,
        )

        # Collect all results (non-streaming collection)
        result = None
        async for update in self.execute_step(task):
            if isinstance(update, StepRunResult):
                result = update

        return result
