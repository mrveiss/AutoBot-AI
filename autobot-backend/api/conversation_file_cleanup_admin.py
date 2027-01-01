# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Admin view of deleted conversation files waiting on a human, and the reset for a stuck one (#20234, #17038).

A deleted file's bytes stay on disk until an approved proposal removes them. A file whose removal was
refused ``AUTOBOT_CONVERSATION_FILE_CLEANUP_MAX_ATTEMPTS`` times is no longer proposed (a "stuck" file);
without this module nothing showed it to anyone. Mounted at ``/api/conversation-files/cleanup`` and
shown by ``components/llc/StuckFileCleanupPanel.vue``.

* ``GET /cleanup/status`` -- pending and stuck counts, bytes, the stuck list, and how many files belong to
  chats that are gone (#24033; null when that cannot be looked up). Read only.
* ``POST /cleanup/{file_id}/reset`` -- a person lets a stuck file be proposed again. It zeroes the
  refusal counter and audits who did it. It removes no bytes: the new proposal still needs an approval.
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, Request

from api.quarantine_read_audit import INTERNAL_SERVICE_ACTOR
from api.schemas_conversation_file_cleanup import ConversationFileCleanupStatus
from auth_middleware import check_admin_permission, resolve_human_user
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import require_audit_actor_id
from conversation_file_cleanup import cleanup_status, reset_cleanup_attempts
from conversation_file_gone_chat import gone_chat_files
from services.audit_logger import audit_log
from utils.chat_utils import get_chat_history_manager

logger = get_logger(__name__)

router = APIRouter(prefix="/cleanup", dependencies=[Depends(check_admin_permission)])


def _manager(request: Request):
    manager = getattr(request.app.state, "conversation_file_manager", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="File management service temporarily unavailable")
    return manager


@router.get("/status", response_model=ConversationFileCleanupStatus)
async def get_cleanup_status(request: Request) -> Dict[str, Any]:
    """Deleted files whose bytes still await removal, those stuck after repeated refusals, and those of gone chats."""
    manager = _manager(request)
    return {**await cleanup_status(manager), **await _gone_chat_status(manager, request)}


async def _gone_chat_status(manager, request: Request) -> Dict[str, int | None]:
    """Count and size of the files of gone chats; None for both when they cannot be looked up, never zero."""
    try:
        left = (await gone_chat_files(manager, lambda: get_chat_history_manager(request))).files
    except Exception as exc:  # the figures on deleted files are still to be had
        logger.warning("The files of gone chats cannot be counted: %s", type(exc).__name__)
        return {"gone_chat_files": None, "gone_chat_bytes": None}
    return {"gone_chat_files": len(left), "gone_chat_bytes": sum(item["size"] for item in left)}


@router.post("/{file_id}/reset")
async def reset_stuck_cleanup(request: Request, file_id: str) -> Dict[str, Any]:
    """Let a stuck file be proposed again; a person's action, audited, and it removes nothing."""
    manager = _manager(request)
    user = await resolve_human_user(request)
    # No user is the internal service key; a user with no id is refused (401), never read as the service.
    actor = require_audit_actor_id(user) if user else INTERNAL_SERVICE_ACTOR
    if not await reset_cleanup_attempts(manager, file_id):
        raise HTTPException(status_code=404, detail="No refused cleanup is recorded for this file")
    await audit_log(
        "conversation_file.cleanup_reset",
        user_id=actor,
        resource=f"conversation_file:{file_id}",
        details={"effect": "file may be proposed for removal again; no bytes removed"},
    )
    from services.conversation_file_cleanup_proposals import propose_due_cleanups_logged

    await propose_due_cleanups_logged(manager)  # raises a proposal only; the bytes wait for an approval
    return {"file_id": file_id, "reset": True}
