# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Command Utilities - Centralized Command Execution
==================================================

Provides consistent command execution patterns for all agents.
Eliminates duplicate subprocess handling code across the codebase.

Issue #751: Consolidate Common Utilities

Usage:
    from utils.command_utils import execute_command, execute_shell_command
from autobot_shared.logging_manager import get_logger

    # Simple exec-style (for specific commands like 'man')
    result = await execute_command(["man", "-w", "ls"], timeout=5.0)

    # Same contract from synchronous code (never call it on the event loop)
    result = execute_command_sync(["man", "-w", "ls"], timeout=5.0)

    # Shell command (for complex shell expressions)
    result = await execute_shell_command("ls -la | grep .py")

    # Streaming output
    async for chunk in execute_shell_command_streaming("long_running_cmd"):
        logger.info(chunk.content)  # Process each chunk
"""

import asyncio
import subprocess
from asyncio import Queue as AsyncQueue
from dataclasses import dataclass
from typing import Any, AsyncGenerator, Callable, Dict, List

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import TimingConstants
from autobot_shared.subprocess_reap import kill_and_reap
from autobot_shared.time_utils import utc_timestamp as get_timestamp
from command_run_policy import CommandRunPolicy
from utils.bounded_subprocess import BoundedResult, run_bounded, run_shell_bounded

# Issue #765: Use centralized strip_ansi_codes from encoding_utils
from utils.encoding_utils import strip_ansi_codes

logger = get_logger(__name__)

#: The deadline for a command run without a policy (#20740). It used to be none at all:
#: a command that never exited held its caller forever. A caller that needs longer passes a
#: CommandRunPolicy naming its own limit, never an unbounded escape hatch.
DEFAULT_SHELL_TIMEOUT_S = env_int_clamped(
    "AUTOBOT_SECURE_COMMAND_TIMEOUT_S", TimingConstants.VERY_LONG_TIMEOUT, min_v=1, max_v=3600
)

# Re-export for backward compatibility
__all__ = [
    "strip_ansi_codes",
    "get_timestamp",
    "execute_shell_command",
    "execute_command",
    "execute_command_sync",
    "execute_shell_command_streaming",
    "CommandResult",
    "CmdOutputChunk",
]


@dataclass
class CommandResult:
    """Result of a command execution."""

    stdout: str
    stderr: str
    return_code: int
    status: str  # "success", "error", "timeout"

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for backward compatibility."""
        return {
            "stdout": self.stdout,
            "stderr": self.stderr,
            "return_code": self.return_code,
            "status": self.status,
        }


@dataclass
class CmdOutputChunk:
    """A chunk of streaming command output."""

    content: str
    chunk_type: str  # "stdout", "stderr"
    is_final: bool = False


def _bounded_to_dict(run: BoundedResult, timeout_s: float) -> Dict[str, Any]:
    """Shape a bounded run like the unbounded result; a timeout is exit 124 (#19807)."""
    stdout = strip_ansi_codes(run.stdout.decode("utf-8", errors="replace")).strip()
    stderr = strip_ansi_codes(run.stderr.decode("utf-8", errors="replace")).strip()
    if run.timed_out:
        stderr = f"Command timed out after {timeout_s:g}s and was killed"
    return_code = 124 if run.timed_out else run.return_code
    return {
        "stdout": stdout,
        "stderr": stderr,
        "return_code": return_code,
        "status": "success" if return_code == 0 else "error",
        "truncated": run.truncated,
        "timed_out": run.timed_out,  # explicit: a command may exit 124 by itself (#20740)
    }


async def execute_shell_command(command: str, policy: CommandRunPolicy | None = None) -> Dict[str, Any]:
    """
    Executes a shell command asynchronously and cleans the output.

    Args:
        command: The shell command to execute.
        policy: Optional timeout, output cap and working directory (#19807). Without one
            the command still runs under DEFAULT_SHELL_TIMEOUT_S, with its process group
            killed on expiry (#20740).

    Returns:
        A dictionary containing cleaned stdout, stderr, return code, and status.
    """
    if policy is not None:
        run = await run_bounded(
            command, cwd=policy.cwd, timeout_s=policy.timeout_s, max_output_bytes=policy.max_output_bytes
        )
        return _bounded_to_dict(run, policy.timeout_s)
    try:
        run = await run_shell_bounded(command, timeout_s=DEFAULT_SHELL_TIMEOUT_S)
    except Exception as e:
        return {
            "stdout": "",
            "stderr": f"Error executing command: {e}",
            "return_code": 1,  # Generic error code
            "status": "error",
            "truncated": False,
            "timed_out": False,
        }
    return _bounded_to_dict(run, DEFAULT_SHELL_TIMEOUT_S)


def _prepare_process_env(env: Dict[str, str] | None) -> Dict[str, str] | None:
    """
    Prepare environment variables for subprocess execution.

    Merges provided environment variables with the current environment.
    Issue #620.

    Args:
        env: Optional environment variables to merge

    Returns:
        Merged environment dict or None if no custom env provided
    """
    import os

    if env:
        process_env = os.environ.copy()
        process_env.update(env)
        return process_env
    return None


def _parse_command_output(stdout: bytes, stderr: bytes, return_code: int) -> CommandResult:
    """
    Parse and clean command output into a CommandResult.

    Decodes bytes to strings, strips ANSI codes, and determines status.
    Issue #620.

    Args:
        stdout: Raw stdout bytes
        stderr: Raw stderr bytes
        return_code: Process return code

    Returns:
        CommandResult with cleaned output
    """
    stdout_str = strip_ansi_codes(stdout.decode("utf-8", errors="replace")).strip()
    stderr_str = strip_ansi_codes(stderr.decode("utf-8", errors="replace")).strip()
    status = "success" if return_code == 0 else "error"

    return CommandResult(
        stdout=stdout_str,
        stderr=stderr_str,
        return_code=return_code,
        status=status,
    )


def _create_timeout_result(args: List[str], timeout: float) -> CommandResult:
    """
    Create a CommandResult for a timed-out command.

    Issue #620.

    Args:
        args: Command arguments that were executed
        timeout: Timeout value in seconds

    Returns:
        CommandResult with timeout status
    """
    return CommandResult(
        stdout="",
        stderr=f"Command timed out after {timeout}s: {' '.join(args)}",
        return_code=-1,
        status="timeout",
    )


def _create_not_found_result(args: List[str]) -> CommandResult:
    """
    Create a CommandResult for a command not found error.

    Issue #620.

    Args:
        args: Command arguments (first element is the command name)

    Returns:
        CommandResult with error status
    """
    cmd_str = args[0] if args else "unknown"
    return CommandResult(
        stdout="",
        stderr=f"Command not found: {cmd_str}",
        return_code=127,
        status="error",
    )


def _create_execution_error_result(args: List[str], error: Exception) -> CommandResult:
    """
    Create a CommandResult for a general execution error. Issue #620.

    Args:
        args: Command arguments that were executed
        error: The exception that occurred

    Returns:
        CommandResult with error status
    """
    logger.error("Error executing command %s: %s", args, error)
    return CommandResult(
        stdout="",
        stderr=f"Error executing command: {error}",
        return_code=1,
        status="error",
    )


def _create_error_result(args: List[str], error: Exception) -> CommandResult:
    """Map a launch failure to its CommandResult: 127 when not found, else a generic error.

    The one place the async and sync entry points agree on what a failed launch looks like (#18180).
    """
    if isinstance(error, FileNotFoundError):
        return _create_not_found_result(args)
    return _create_execution_error_result(args, error)


async def _communicate_with_process(
    process: asyncio.subprocess.Process,
    args: List[str],
    timeout: float | None,
) -> CommandResult:
    """
    Communicate with subprocess and handle timeout. Issue #620.

    Args:
        process: The subprocess to communicate with
        args: Command arguments (for error reporting)
        timeout: Optional timeout in seconds

    Returns:
        CommandResult with parsed output or timeout error
    """
    try:
        if timeout:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        else:
            stdout, stderr = await process.communicate()
    except asyncio.TimeoutError:
        await kill_and_reap(process, bounded=True)
        return _create_timeout_result(args, timeout)

    return _parse_command_output(stdout, stderr, process.returncode)


async def execute_command(
    args: List[str],
    timeout: float | None = None,
    cwd: str | None = None,
    env: Dict[str, str] | None = None,
) -> CommandResult:
    """
    Execute a command with arguments (exec-style, not shell).

    Args:
        args: Command and arguments as a list (e.g., ["man", "-w", "ls"])
        timeout: Optional timeout in seconds
        cwd: Optional working directory
        env: Optional environment variables (merged with current env)

    Returns:
        CommandResult with stdout, stderr, return_code, and status
    """
    try:
        process_env = _prepare_process_env(env)
        process = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=process_env,
        )
        return await _communicate_with_process(process, args, timeout)

    except Exception as e:
        return _create_error_result(args, e)


def execute_command_sync(
    args: List[str],
    timeout: float | None = None,
    cwd: str | None = None,
    env: Dict[str, str] | None = None,
) -> CommandResult:
    """
    Synchronous twin of :func:`execute_command` (#18180).

    Same arguments, same ``CommandResult``, and the same parse, timeout, not-found and
    execution-error helpers as the async path -- only the process launch differs. Blocking:
    call it from sync code or via ``asyncio.to_thread``, never directly on the event loop.

    Args:
        args: Command and arguments as a list (exec-style, never a shell)
        timeout: Optional timeout in seconds (falsy means none, as in the async path)
        cwd: Optional working directory
        env: Optional environment variables (merged with current env)

    Returns:
        CommandResult with stdout, stderr, return_code, and status
    """
    try:
        completed = subprocess.run(  # nosec B603  # exec-style argv, shell=False; callers own argv safety
            args,
            capture_output=True,
            timeout=timeout or None,
            cwd=cwd,
            env=_prepare_process_env(env),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _create_timeout_result(args, timeout)
    except Exception as e:
        return _create_error_result(args, e)
    return _parse_command_output(completed.stdout, completed.stderr, completed.returncode)


def _create_stream_reader(
    output_queue: AsyncQueue,
    on_output: Callable[[CmdOutputChunk], None] | None,
) -> Callable:
    """
    Create a coroutine factory for reading process streams.

    Returns a coroutine that reads lines from a stream and queues them
    as CmdOutputChunk objects. Issue #620.

    Args:
        output_queue: Queue to put chunks into
        on_output: Optional callback for each chunk

    Returns:
        Coroutine factory for reading streams
    """

    async def read_stream(stream, chunk_type: str):
        """Read from stream and queue chunks."""
        try:
            while True:
                line = await stream.readline()
                if not line:
                    break
                content = line.decode("utf-8", errors="replace")
                chunk = CmdOutputChunk(
                    content=content,
                    chunk_type=chunk_type,
                    is_final=False,
                )
                await output_queue.put(chunk)
                if on_output:
                    on_output(chunk)
        except Exception as e:
            logger.error("Error reading %s: %s", chunk_type, e)

    return read_stream


async def _yield_chunks_from_queue(
    output_queue: AsyncQueue,
    done_event: asyncio.Event,
) -> AsyncGenerator[CmdOutputChunk, None]:
    """
    Yield chunks from the output queue until processing is complete.

    Polls the queue with a timeout to allow checking if stream processing
    is complete. Issue #620.

    Args:
        output_queue: Queue containing CmdOutputChunk objects
        done_event: Event signaling when stream processing is complete

    Yields:
        CmdOutputChunk objects as they arrive in the queue
    """
    while not done_event.is_set() or not output_queue.empty():
        try:
            chunk = await asyncio.wait_for(output_queue.get(), timeout=0.1)
            yield chunk
        except asyncio.TimeoutError:
            continue


def _create_final_chunk(
    return_code: int,
    on_output: Callable[[CmdOutputChunk], None] | None,
) -> CmdOutputChunk:
    """
    Create the final status chunk after process completion.

    Issue #620.

    Args:
        return_code: Process exit code
        on_output: Optional callback for the chunk

    Returns:
        CmdOutputChunk with process exit status
    """
    final_chunk = CmdOutputChunk(
        content=f"[Process exited with code {return_code}]",
        chunk_type="status",
        is_final=True,
    )
    if on_output:
        on_output(final_chunk)
    return final_chunk


def _create_error_chunk(
    error: Exception,
    on_output: Callable[[CmdOutputChunk], None] | None,
) -> CmdOutputChunk:
    """
    Create an error chunk for streaming command failures.

    Issue #620.

    Args:
        error: The exception that occurred
        on_output: Optional callback for the chunk

    Returns:
        CmdOutputChunk with error information
    """
    error_chunk = CmdOutputChunk(
        content=f"Error: {error}",
        chunk_type="error",
        is_final=True,
    )
    if on_output:
        on_output(error_chunk)
    return error_chunk


async def _setup_stream_tasks(
    process: asyncio.subprocess.Process,
    output_queue: AsyncQueue,
    done_event: asyncio.Event,
    on_output: Callable[[CmdOutputChunk], None] | None,
) -> asyncio.Task:
    """
    Set up stream reading tasks and return the completion task.

    Creates tasks to read stdout and stderr concurrently, and a completion
    task that signals when both streams are done. Issue #620.

    Args:
        process: The subprocess with stdout/stderr pipes
        output_queue: Queue to receive stream chunks
        done_event: Event to signal completion
        on_output: Optional callback for each chunk

    Returns:
        Completion task that waits for both stream readers
    """
    read_stream = _create_stream_reader(output_queue, on_output)

    stdout_task = asyncio.create_task(read_stream(process.stdout, "stdout"))
    stderr_task = asyncio.create_task(read_stream(process.stderr, "stderr"))

    async def wait_for_completion():
        """Wait for both streams to complete."""
        await asyncio.gather(stdout_task, stderr_task)
        done_event.set()

    return asyncio.create_task(wait_for_completion())


async def execute_shell_command_streaming(
    command: str,
    on_output: Callable[[CmdOutputChunk], None] | None = None,
    cwd: str | None = None,
) -> AsyncGenerator[CmdOutputChunk, None]:
    """
    Execute a shell command with streaming output.

    Yields output chunks as they become available, useful for long-running
    commands where real-time output is needed.

    Args:
        command: Shell command to execute
        on_output: Optional callback for each output chunk
        cwd: Directory to run in (None: the process's own; a caller acting for a chat must pass its workspace)

    Yields:
        CmdOutputChunk objects with content and type (stdout/stderr)

    Example:
        async for chunk in execute_shell_command_streaming("apt update"):
            logger.debug("[%s] %s", chunk.chunk_type, chunk.content)
    """
    process = None
    finished = False  # streaming ended; returncode cannot say so, a backgrounded child outlives its shell
    try:
        process = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            start_new_session=True,  # the shell leads its own group so cancellation can stop its children too
        )

        output_queue: AsyncQueue[CmdOutputChunk] = AsyncQueue()
        done_event = asyncio.Event()
        completion_task = await _setup_stream_tasks(process, output_queue, done_event, on_output)

        async for chunk in _yield_chunks_from_queue(output_queue, done_event):
            yield chunk

        await process.wait()
        await completion_task
        finished = True
        yield _create_final_chunk(process.returncode, on_output)

    except (asyncio.CancelledError, GeneratorExit):  # a cancel, or a consumer that stopped reading early
        # The command must not outlive the task that was waiting on it; a consumer stopping after the final
        # chunk leaves the group as a normal completion would.
        if process is not None and not finished:
            # Shielded: a second cancel raises here instead of the bare raise below, and the bounded reap still ends.
            await asyncio.shield(kill_and_reap(process, bounded=True, process_group=True))
        raise
    except Exception as e:
        logger.error("Error in streaming command execution: %s", e)
        yield _create_error_chunk(e, on_output)
