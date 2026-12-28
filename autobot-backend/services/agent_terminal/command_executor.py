# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Agent Terminal Command Executor

Handles command execution in PTY with intelligent polling and cancellation.

A command runs in the session's own shell and completes when its UUID exit-code
marker appears in the PTY's transcript (services/pty_command.py, #17074). It
used to poll chat history for ``sender == "terminal"``, while agent output is
saved as ``agent_terminal`` and only after the command returns: every command
waited out its timeout, and the exit-code marker written afterwards landed in
a shell recreated after the kill, reporting ``EXIT_CODE: 0`` for a command that
never finished. A command that times out is now cancelled and reported as timed
out, and nothing more is written to its PTY.
"""

import asyncio

from autobot_shared.env_utils import env_int
from autobot_shared.http_refusal import refusal_text_keeping_public_reason
from autobot_shared.logging_manager import get_logger
from constants.threshold_constants import TimingConstants

# Names, not the module: this package is imported first by its own conftest, before `services.pty_command` is bound on
# the backend conftest's `services` stub, and `from services import pty_command` would then be a MagicMock.
# TIMED_OUT_RETURN_CODE and TRUNCATED_NOTE are part of this module's contract (re-exported).
from services.pty_command import (  # noqa: F401
    TIMED_OUT_RETURN_CODE,
    TRUNCATED_NOTE,
    await_exit_code,
    detach_stdin,
    effective_exit_code,
    new_marker,
    output_since,
    typed_input,
)
from type_defs.common import Metadata

from .models import REFUSAL_KEY, WORKSPACE_KEY, AgentTerminalSession
from .pty_registration import register_pty_with_terminal_manager
from .session_workspace import (
    WorkspaceUnavailable,
    owner_key,
    release_workspace_hold,
    session_workspace_dir,
    shell_in_workspace,
)
from .utils import is_interactive_command
from .workspace_confirm import confirm_hold

logger = get_logger(__name__)

#: Seconds an agent command may run before it is cancelled and reported as timed out (#17074).
AGENT_COMMAND_TIMEOUT_S = env_int("AUTOBOT_AGENT_COMMAND_TIMEOUT_S", 30)


class CommandExecutor:
    """Executes commands in PTY with intelligent polling"""

    def __init__(self, chat_history_manager=None) -> None:
        """
        Initialize command executor.

        Args:
            chat_history_manager: ChatHistoryManager instance for cancellation notices
        """
        self.chat_history_manager = chat_history_manager
        # session id -> the lock serializing command execution in that session's PTY (#20249)
        self._exec_locks: dict[str, asyncio.Lock] = {}
        self._closing: set[str] = set()  # closed sessions whose lock was still held

    def _send_sigint_to_pty(self, session: AgentTerminalSession) -> bool:
        """
        Send SIGINT (Ctrl+C) to PTY for graceful command termination.

        Issue #281: Extracted from cancel_command to reduce function length
        and improve testability of signal handling logic.

        Args:
            session: Agent terminal session

        Returns:
            True if SIGINT was sent successfully, False otherwise
        """
        try:
            self._write_to_pty(session, "\x03")  # Ctrl+C
            logger.info(f"[CANCEL] Sent SIGINT (Ctrl+C) to PTY {session.pty_session_id}")
            return True
        except Exception as sigint_error:
            logger.warning("[CANCEL] Failed to send SIGINT: %s", sigint_error)
            return False

    async def _log_cancellation_to_chat(self, session: AgentTerminalSession, reason: str) -> None:
        """
        Log command cancellation to chat history.

        Issue #281: Extracted from cancel_command to reduce function length
        and separate logging concerns.

        Args:
            session: Agent terminal session
            reason: Reason for cancellation
        """
        if not session.has_conversation() or not self.chat_history_manager:
            return

        try:
            await self.chat_history_manager.add_message(
                sender="system",
                text=f"⚠️ Command cancelled due to {reason}",
                message_type="command_cancellation",
                session_id=session.conversation_id,
                raw_data=session.get_cancellation_metadata(reason),
            )
            logger.info("[CANCEL] Logged cancellation to chat history")
        except Exception as log_error:
            logger.warning(f"[CANCEL] Failed to log cancellation to chat: {log_error}")

    def _force_close_pty_session(self, pty_session_id: str) -> bool:
        """
        Forcefully close PTY session with SIGKILL (Issue #665: extracted helper).

        Args:
            pty_session_id: PTY session identifier

        Returns:
            True if closed successfully, False otherwise
        """
        from services.simple_pty import simple_pty_manager

        try:
            simple_pty_manager.close_session(pty_session_id)
            logger.info(f"[CANCEL] Forcefully closed PTY session {pty_session_id}")
            return True
        except Exception as sigkill_error:
            logger.error(f"[CANCEL] Failed to forcefully close PTY: {sigkill_error}")
            return False

    async def _finalize_cancellation(self, session: AgentTerminalSession, reason: str) -> bool:
        """
        Finalize command cancellation with cleanup and logging.

        Issue #665: Extracted from cancel_command to reduce function length.

        Args:
            session: Agent terminal session
            reason: Reason for cancellation

        Returns:
            True if finalization completed successfully
        """
        # Clean up session state (Issue #372 - use model method)
        task_was_running = await session.cancel_running_task()
        if task_was_running:
            logger.info(f"[CANCEL] Cancelled running command task for " f"session {session.session_id}")

        # Log cancellation (Issue #281: uses extracted helper)
        await self._log_cancellation_to_chat(session, reason)

        logger.info(f"[CANCEL] ✅ Command cancellation complete for " f"session {session.session_id}")
        return True

    def _alive_pty(self, session: AgentTerminalSession):
        """The session's PTY if it exists and is alive; never recreates one."""
        if not session.pty_session_id:
            logger.warning("No PTY session ID available for writing")
            return None
        from services.simple_pty import simple_pty_manager

        pty = simple_pty_manager.get_session(session.pty_session_id)
        return pty if pty and pty.is_alive() else None

    async def _live_pty(self, session: AgentTerminalSession):
        """The session's PTY in its workspace, as leased and re-resolved now (#23105); None if unavailable.

        Every command renews the lease. A shell that is dead, or was started anywhere else, is replaced. A session
        whose setup produced no shell (no workspace, or no PTY capacity then) resolves its workspace afresh and
        starts one when it now can; it stays refused while resolution still fails.
        """
        pty_session_id = session.pty_session_id or session.conversation_id or session.session_id
        try:
            workspace_dir = await session_workspace_dir(
                self.chat_history_manager,
                session.conversation_id,
                session.owner,
                session.principal_id,
                session.tenant_id,
                f"agent:{session.session_id}",
            )
        except WorkspaceUnavailable as exc:
            session.metadata[REFUSAL_KEY] = refusal_text_keeping_public_reason(exc, "command not run")
            logger.error("Not running in PTY session %s: %s", pty_session_id, exc)
            return None
        session.metadata[WORKSPACE_KEY] = workspace_dir
        session.metadata.pop(REFUSAL_KEY, None)
        pty = shell_in_workspace(pty_session_id, workspace_dir, holder=f"agent:{session.session_id}")
        if pty is None:
            logger.error("Failed to create PTY session %s", pty_session_id)
            await release_workspace_hold(
                owner_key(session.conversation_id, session.principal_id), f"agent:{session.session_id}"
            )
            return None
        session.pty_session_id = pty_session_id
        if session.conversation_id:  # as at creation: the owner gate and the logging linkage read this entry
            register_pty_with_terminal_manager(pty_session_id, session.conversation_id, session.owner)
        return pty

    async def write_restored_history(self, session: AgentTerminalSession, chunks: list[str]) -> bool:
        """Show restored chat-history text on the session's terminal, once its workspace grant is confirmed (#23221).

        Confirms the hold it already has (``confirm_hold``, generation-carrying, never taking a lease) and shows text
        only for the shell that exists (``_alive_pty``, never creating one): a fenced holder gets nothing shown. The
        text goes to the terminal's output only, never its input, so nothing in it can run. False if refused, holding
        nothing, or with no live shell.
        """
        try:
            await confirm_hold(
                self.chat_history_manager,
                session.conversation_id,
                session.owner,
                session.principal_id,
                f"agent:{session.session_id}",
            )
        except WorkspaceUnavailable as exc:
            session.metadata[REFUSAL_KEY] = refusal_text_keeping_public_reason(exc, "command not run")
            return False
        pty = self._alive_pty(session)
        if pty is None:
            return False
        for chunk in chunks:  # shown, never typed: the shell's input would run every stored line (#23221)
            pty.output_queue.put(("output", chunk))
        return True

    def _write_to_pty(self, session: AgentTerminalSession, text: str) -> bool:
        """
        Write text to PTY terminal display.
        Auto-recreates PTY if stale (e.g., after backend restart).

        Args:
            session: Agent terminal session
            text: Text to write to terminal

        Returns:
            True if written successfully
        """
        try:
            pty = self._alive_pty(session)
            if pty is None:
                return False
            success = pty.write_input(text)
            if success:
                logger.debug("Wrote to PTY %s: %s...", session.pty_session_id, text[:50])
            return success
        except Exception as e:
            logger.error("Error writing to PTY: %s", e)
            return False

    async def cancel_command(self, session: AgentTerminalSession, reason: str = "timeout") -> bool:
        """
        Cancel a running command with graceful shutdown. Ref: #1088.

        Issue #665: Uses _send_sigint_to_pty, _force_close_pty_session, _finalize_cancellation.
        CRITICAL FIX (Critical #3): Prevents orphaned processes on timeout.
        """
        if not session.has_pty_session():
            logger.warning(f"[CANCEL] No PTY session to cancel for {session.session_id}")
            return False

        try:
            from services.simple_pty import simple_pty_manager

            pty = simple_pty_manager.get_session(session.pty_session_id)
            if not pty or not pty.is_alive():
                logger.info(f"[CANCEL] PTY session {session.pty_session_id} not alive, " f"nothing to cancel")
                return False

            logger.warning(f"[CANCEL] Cancelling command due to {reason}: " f"PTY {session.pty_session_id}")

            # Issue #281: Step 1 - Send SIGINT using extracted helper
            self._send_sigint_to_pty(session)

            # Step 2: Wait for graceful shutdown
            await asyncio.sleep(TimingConstants.SERVICE_STARTUP_DELAY)

            # Step 3: Check if process is still running (Issue #665: uses helper)
            if pty.is_alive():
                logger.warning(
                    "[CANCEL] Process still running after SIGINT, " "attempting forceful termination (SIGKILL)"
                )
                if not self._force_close_pty_session(session.pty_session_id):
                    return False
            else:
                logger.info("[CANCEL] Process terminated gracefully after SIGINT")

            # Steps 4-5: Cleanup and finalize (Issue #665: extracted helper)
            return await self._finalize_cancellation(session, reason)

        except Exception as e:
            logger.error("[CANCEL] Error during command cancellation: %s", e, exc_info=True)
            return False

    async def _handle_poll_timeout(self, session: AgentTerminalSession, elapsed: float) -> None:
        """
        Cancel a command that outran its timeout (Issue #665: extracted helper).

        CRITICAL FIX (Critical #3): Cancels command to prevent orphaned processes.
        Nothing else is written to the PTY afterwards (#17074).
        """
        logger.warning(
            f"[PTY_EXEC] Polling timeout reached ({elapsed:.2f}s), " f"cancelling command to prevent orphaned processes"
        )
        if await self.cancel_command(session, reason="timeout"):
            logger.info("[PTY_EXEC] Successfully cancelled command after timeout")
        else:
            logger.error("[PTY_EXEC] Failed to cancel command after timeout - " "may have orphaned process")

    def _build_pty_error_result(self, error_msg: str) -> Metadata:
        """
        Build error result for PTY command execution failure.

        Issue #665: Extracted from execute_in_pty to reduce function length.

        Args:
            error_msg: Error message describing the failure

        Returns:
            Dict with error status, empty stdout, error stderr, and return code 1
        """
        return {
            "status": "error",
            "stdout": "",
            "stderr": error_msg,
            "return_code": 1,
        }

    def _build_pty_result(self, output: str, return_code: int) -> Metadata:
        """
        Build result dict for PTY command execution.

        Issue #665: Extracted from execute_in_pty to reduce function length.

        Args:
            output: Command output from PTY
            return_code: Command return code

        Returns:
            Dict with status, stdout, stderr, and return_code
        """
        return {
            "status": "success" if return_code == 0 else "error",
            "stdout": output,
            "stderr": "",  # PTY combines stdout/stderr
            "return_code": return_code,
        }

    def _build_pty_timeout_result(self, output: str, timeout: float) -> Metadata:
        """A command cancelled on timeout: never a success, and no exit code was read (#17074)."""
        return {
            "status": "timeout",
            "stdout": output,
            "stderr": f"Command timed out after {timeout:g}s and was cancelled",
            "return_code": TIMED_OUT_RETURN_CODE,
        }

    def _exec_lock(self, session_id: str) -> asyncio.Lock:
        """The session's execution lock, created on first use (no await between lookup and insert, so one per id)."""
        return self._exec_locks.setdefault(session_id, asyncio.Lock())

    def release_exec_lock(self, session_id: str) -> None:
        """Forget a closed session's lock, unless a command still holds it; that command's exit forgets it (#20249)."""
        lock = self._exec_locks.get(session_id)
        if lock is not None and lock.locked():
            self._closing.add(session_id)
        else:
            self._exec_locks.pop(session_id, None)

    def _forget_if_closing(self, session_id: str) -> None:
        if session_id in self._closing:
            self._closing.discard(session_id)
            self._exec_locks.pop(session_id, None)

    def _session_closed(self, session_id: str, lock: asyncio.Lock) -> bool:
        """True once close forgot this lock (the forget can run before a queued waiter wakes) (#20249)."""
        return session_id in self._closing or self._exec_locks.get(session_id) is not lock

    async def _acquire_exec_lock(self, session: AgentTerminalSession, wait: float) -> asyncio.Lock | None:
        """Take the session's lock, waiting at most ``wait`` seconds; None when it stayed busy (#20249)."""
        lock = self._exec_lock(session.session_id)
        if lock.locked():
            logger.info("waiting for session lock: %s", session.session_id)
        try:
            await asyncio.wait_for(lock.acquire(), wait)
        except asyncio.TimeoutError:
            return None
        return lock

    async def execute_in_pty(
        self, session: AgentTerminalSession, command: str, timeout: float | None = None
    ) -> Metadata:
        """Execute in the session's PTY, one command at a time per session (#20249).

        The ONE acquisition point: every path (run-line, auto-approved, approved-after-hold) arrives here. A command
        held for approval has not reached it, so a pending approval never holds the lock. ``running_command_task``
        (the #16947 busy signal, the #17273 cancel target) is set only once the lock is held, so it always names the
        running command, never a waiter. The lock is per process: a PTY is owned by one process.
        """
        lock = await self._acquire_exec_lock(session, max(AGENT_COMMAND_TIMEOUT_S, timeout or 0))
        if lock is None:
            return self._build_pty_error_result("session busy: another command is running")
        if self._session_closed(session.session_id, lock):
            lock.release()
            return self._build_pty_error_result("session closed: the command was not run")
        task = asyncio.ensure_future(self._execute_in_pty_locked(session, command, timeout))
        session.running_command_task = task
        try:
            return await task
        finally:
            if session.running_command_task is task:
                session.running_command_task = None
            lock.release()
            self._forget_if_closing(session.session_id)

    async def _execute_in_pty_locked(
        self, session: AgentTerminalSession, command: str, timeout: float | None = None
    ) -> Metadata:
        """
        Execute command directly in PTY shell (true collaboration mode).

        Args:
            session: Agent terminal session
            command: Command to execute
            timeout: Max seconds to wait (default: AUTOBOT_AGENT_COMMAND_TIMEOUT_S)

        Returns:
            Dict with status, stdout, stderr, return_code
        """
        if not is_interactive_command(command)[0]:
            return await self._run_typed(session, command, command, timeout)
        # #17076: a stdin reader would take the typed-ahead marker line as its input; the result says it ran detached
        logger.info("[PTY_EXEC] Interactive command: running with stdin detached")
        result = await self._run_typed(session, command, detach_stdin(command), timeout)
        return {**result, "stdin_detached": True}

    async def _run_typed(
        self, session: AgentTerminalSession, command: str, typed: str, timeout: float | None
    ) -> Metadata:
        """Type *typed* (the command, possibly wrapped) into the PTY and read its exit code and output."""
        timeout = AGENT_COMMAND_TIMEOUT_S if timeout is None else timeout
        logger.info("[PTY_EXEC] Executing in PTY: %s", command)

        marker = new_marker()
        try:
            pty = await self._live_pty(session)
        except Exception as e:
            logger.error("Error preparing PTY: %s", e)
            pty = None
        start = pty.transcript_position() if pty else 0
        if pty is None or not pty.write_input(typed_input(typed, marker)):
            return self._build_pty_error_result(session.metadata.get(REFUSAL_KEY) or "Failed to write command to PTY")
        return await self._collect_typed_result(session, command, typed, (pty, start, marker), timeout)

    async def _collect_typed_result(
        self, session: AgentTerminalSession, command: str, typed: str, cursor: tuple, timeout: float
    ) -> Metadata:
        """Wait for the typed command's exit code, then slice its output and build the result."""
        pty, start, marker = cursor
        try:
            return_code, timed_out = await await_exit_code(
                pty, start, marker, timeout, on_timeout=lambda: self._handle_poll_timeout(session, timeout)
            )
        except asyncio.CancelledError:
            # The shell outlives this task: without Ctrl+C the command it was waiting on runs on (#17273).
            self._send_sigint_to_pty(session)
            raise
        output = output_since(pty, start, typed, marker)
        if timed_out:
            return self._build_pty_timeout_result(output, timeout)
        if return_code is None:
            return {
                **self._build_pty_error_result("The shell ended before the command reported an exit code"),
                "stdout": output,
            }
        logger.info(f"[PTY_EXEC] Command complete. Return code: {return_code}, output: {len(output)} chars")
        return self._build_pty_result(output, effective_exit_code(command, return_code))
