# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Messages and clean-up around a command that waits for approval (split from ``tool_handler``)."""

from __future__ import annotations

import functools
from typing import Any, Awaitable, Callable

from async_chat_workflow import WorkflowMessage
from autobot_shared.logging_manager import get_logger

from .turn_marks import CURRENT_TURN, finish_write

logger = get_logger(__name__)


def waiting_message(command: str, result: dict[str, Any]) -> WorkflowMessage:
    """Build the waiting for approval WorkflowMessage."""
    return WorkflowMessage(
        type="response",
        content=(
            f"\n\n⏳ Waiting for your approval to execute: `{command}`\n"
            f"Risk level: {result.get('risk')}\n"
            f"Reasons: {', '.join(result.get('reasons', []))}\n"
        ),
        metadata={"message_type": "approval_waiting", "command": command},
    )


def log_polling_status(poll_count: int, session_info: dict[str, Any] | None, elapsed_time: float) -> None:
    """Log periodic polling status updates. Issue #620."""
    if poll_count % 20 != 0:
        return
    pending = session_info.get("pending_approval") is not None if session_info else "NO SESSION"
    logger.info("Still waiting for approval... (elapsed: %.1fs, pending: %s)", elapsed_time, pending)


def runs_command(execute: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """A command that has begun is let finish, and a held one whose card is never built is withdrawn (#16805).

    The terminal session queues the approval inside ``execute_command``; the card the person answers is built
    later by the turn. A turn cancelled in between would leave an approval nobody saw, which also refuses the
    session's next held command. The turn's teardown denies it (``turn.unshown``); the card clears that.
    """

    @functools.wraps(execute)
    async def run(handler: Any, session_id: str, command: str, *args: Any, **kwargs: Any) -> Any:
        async def noted() -> Any:
            result = await execute(handler, session_id, command, *args, **kwargs)
            turn = CURRENT_TURN.get()
            if turn is not None and isinstance(result, dict) and result.get("status") == "pending_approval":
                service = handler.terminal_tool.agent_terminal_service
                turn.unshown = functools.partial(
                    service.approve_command,
                    session_id=result.get("session_id") or result.get("terminal_session_id"),
                    approved=False,
                    comment="Withdrawn: the reply was stopped before this approval was shown.",
                )
            return result

        return await finish_write(noted(), f"command {command}")

    return run
