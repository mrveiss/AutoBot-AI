# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Proposes the removal of deleted conversation files when they come due (#20487).

A deleted file waits for its retention time before its removal is proposed. The start of the server and the next
deletion raise proposals too, but a server that runs on with no deletion would never come to it. A proposal only
asks: a person decides in the Approvals inbox, and nothing here approves or removes.

The same sweep raises the one request to charge older agent-written files to the owners of their conversations (#21123),
and the requests to remove files whose chat is gone (#24033).
"""

from __future__ import annotations

from fastapi import FastAPI

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.poll_loop_scheduler import PollLoopScheduler
from services.conversation_file_gone_chat_action import propose_gone_chat_files_logged
from services.conversation_file_quota_owner_action import propose_quota_owners_logged

logger = get_logger(__name__)

SCHEDULER_NAME = "ConversationFileCleanupScheduler"
CLEANUP_PROPOSAL_INTERVAL_S: float = env_float_clamped(
    "AUTOBOT_CONVERSATION_FILE_CLEANUP_PROPOSAL_INTERVAL_S", 3600.0, min_v=60.0, positive_finite=True
)


class ConversationFileCleanupScheduler(PollLoopScheduler):
    """Calls ``propose_due_cleanups_logged`` every ``poll_interval`` seconds."""

    _task_name = SCHEDULER_NAME

    def __init__(self, app: FastAPI, poll_interval: float = CLEANUP_PROPOSAL_INTERVAL_S) -> None:
        super().__init__(poll_interval)
        self._app = app

    async def _tick(self) -> None:
        # The admin toggle is re-read every tick, as the other registered schedulers do (#12820).
        from services.scheduler_toggles import is_scheduler_enabled

        manager = getattr(self._app.state, "conversation_file_manager", None)  # none before its database is ready
        if manager is None or not await is_scheduler_enabled(SCHEDULER_NAME):
            return
        from services.conversation_file_cleanup_proposals import propose_due_cleanups_logged

        # Two workers can both sweep: a unique index lets one pending proposal per file through.
        await propose_due_cleanups_logged(manager)
        await propose_quota_owners_logged(manager)
        await propose_gone_chat_files_logged(manager)


async def start_conversation_file_cleanup_scheduler(app: FastAPI) -> None:
    """Start the sweep and keep it on ``app.state``; non-fatal, but loud when it does not start."""
    app.state.conversation_file_cleanup_scheduler = None
    try:
        scheduler = ConversationFileCleanupScheduler(app)
        scheduler.start()
        app.state.conversation_file_cleanup_scheduler = scheduler
        logger.info("Conversation file cleanup proposals: every %.0fs", scheduler._poll_interval)
    except Exception:
        logger.exception("Conversation file cleanup scheduler NOT started; due removals wait for the next deletion")


async def stop_conversation_file_cleanup_scheduler(app: FastAPI) -> None:
    """Drain the sweep (bounded, shielded) at shutdown."""
    scheduler = getattr(app.state, "conversation_file_cleanup_scheduler", None)
    if scheduler:
        await scheduler.aclose()
