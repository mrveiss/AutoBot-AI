# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An administrator's bulk cleanup of stored files, between its two audit rows (#23984).

An ``attempted`` row is committed before anything is removed (no row, no cleanup) and an outcome row linked to it
follows. They name the actor, what was cleaned, the age limit and how many files and bytes went, never a file's
content.
"""

import asyncio
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from fastapi import Request

from api.quarantine_read_audit import request_actor
from autobot_shared.async_compat import finish_through_cancel
from services.audit.outcome import (
    ERROR,
    FAILED,
    SUCCESS,
    attempt_unrecorded,
    record_control_attempt,
    record_control_outcome,
)
from services.audit.taxonomy import AuditAction, AuditEvent

#: In the answer when the files are gone but the second row could not be written.
OUTCOME_UNRECORDED = "The result of this cleanup could not be written to the audit trail"


@dataclass
class Removal:
    """What a cleanup removed (or, in a dry run, would remove); filled step by step, so a stopped one still tells."""

    files_removed: int = 0
    bytes_freed: int = 0
    errors: list[str] = field(default_factory=list)
    directories_removed: list[str] = field(default_factory=list)  # whole backup folders

    def for_audit(self) -> dict[str, Any]:
        """The counts only: an error names a file."""
        return {**asdict(self), "errors": len(self.errors)}


async def _remove_and_record(attempt: AuditEvent, remove: Callable[[Removal], None], done: Removal) -> None:
    try:
        await asyncio.to_thread(remove, done)
    except Exception as exc:
        await record_control_outcome(attempt, ERROR, type(exc).__name__, done.for_audit())
        raise
    failure = "files_remain" if done.errors else None
    if not await record_control_outcome(attempt, FAILED if failure else SUCCESS, failure, done.for_audit()):
        done.errors.append(OUTCOME_UNRECORDED)


async def audited_cleanup(
    request: Request, resource: str, limits: dict[str, Any], remove: Callable[[Removal], None]
) -> Removal:
    """Run *remove* in a thread between the two rows; 503 and nothing removed when the first cannot be written.

    *limits* is what the request asked for (the age limit). A cancelled request waits for both: the thread cannot be
    stopped, and what it removed has to be on record.
    """
    client = getattr(request, "client", None)
    attempt = await record_control_attempt(
        AuditAction.DATA_STORAGE_CLEANUP.value,
        user_id=await request_actor(request),
        ip_address=client.host if client else None,
        resource=resource,
        resource_type="storage_category",
        details=limits,
    )
    if attempt is None:
        raise attempt_unrecorded()
    done = Removal()
    await finish_through_cancel(_remove_and_record(attempt, remove, done), name="data storage cleanup")
    return done
