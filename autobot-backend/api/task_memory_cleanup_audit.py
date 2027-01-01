# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An administrator's removal of old memory entries (``memory_entries``), between its two audit rows (#16248).

An ``attempted`` row is committed before anything is removed (no row, no cleanup) and an outcome row linked to it
follows. The entries are the general memories of all users, and their stored embeddings go with them. The rows name the
actor, the age limit and how many entries went, never what an entry says.
"""

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import Request

from api.quarantine_read_audit import request_actor
from autobot_shared.async_compat import finish_through_cancel
from services.audit.outcome import (
    ERROR,
    SUCCESS,
    attempt_unrecorded,
    record_control_attempt,
    record_control_outcome,
)
from services.audit.taxonomy import AuditAction, AuditEvent

#: In the answer when the entries are gone but the second row could not be written.
OUTCOME_UNRECORDED = "The result of this cleanup could not be written to the audit trail"


async def _remove_and_record(attempt: AuditEvent, remove: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        removed = await asyncio.to_thread(remove)
    except Exception as exc:
        await record_control_outcome(attempt, ERROR, type(exc).__name__)
        raise
    # The memory manager reports the count as ``tasks_deleted``; the trail names what was counted.
    counted = {"memory_entries_deleted": removed["tasks_deleted"]}
    if not await record_control_outcome(attempt, SUCCESS, details=counted):
        return {**removed, "audit_warning": OUTCOME_UNRECORDED}
    return removed


async def audited_memory_cleanup(
    request: Request, days_to_keep: int, remove: Callable[[], dict[str, Any]]
) -> dict[str, Any]:
    """Run *remove* in a thread between the two rows; 503 and nothing removed when the first cannot be written.

    A cancelled request waits for both: the thread cannot be stopped, and what it removed has to be on record.
    """
    client = getattr(request, "client", None)
    attempt = await record_control_attempt(
        AuditAction.TASK_MEMORY_CLEANUP.value,
        user_id=await request_actor(request),
        ip_address=client.host if client else None,
        resource="memory_entries",
        resource_type="memory_entries",
        details={"days_to_keep": days_to_keep},
    )
    if attempt is None:
        raise attempt_unrecorded()
    return await finish_through_cancel(_remove_and_record(attempt, remove), name="task memory cleanup")
