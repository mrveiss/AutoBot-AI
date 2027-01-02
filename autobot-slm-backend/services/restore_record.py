# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How a restore ended, where the Backups page can read it (#24387).

Each restore is one row of ``node_events``, the node's event log: it is written before the restore does
anything and brought up to date when it ends, so it is there after a reload and after a restart of the
server. No restore runs without its row.

The row's ``event_id`` starts with ``restore-``, which no other writer gives: an agent's synced event
(``api/events.py``) names its own type and details, but not its id, so it cannot pass for a restore.
Its severity stays ``info``, so that clearing alerts or old errors leaves it, and the one clear that takes a
severity (``POST /errors/clear``) leaves restores out (:func:`outside_restore_records`).

A row still ``running`` whose job is gone is reported as interrupted: at the start by
:func:`mark_restores_interrupted`, and by :func:`list_restores` when the end could not be written.
"""

from __future__ import annotations

import asyncio
import functools
import uuid
from collections.abc import Callable
from datetime import datetime, timezone

from pydantic import BaseModel
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import redact_text
from autobot_shared.status_enums import Severity
from models.database import Node, NodeEvent
from services import backup_jobs

logger = get_logger(__name__)

RESTORE_EVENT_TYPE = "backup_restore"
_ID_PREFIX = "restore-"
RUNNING, SUCCEEDED, FAILED, INTERRUPTED = "running", "succeeded", "failed", "interrupted"

_RESTARTED = (
    "The server was restarted while this restore was running. Whether Redis was stopped or its data replaced "
    "was not recorded: check the node"
)
_STOPPED = "The server stopped while this restore was running. Check the node"
_UNRECORDED = "This restore ended, but its result could not be recorded. The SLM's log says how it ended"
_STARTED = "Restore is running"
_NODE_GONE = "The node to restore to is not registered any more"
_ERRORED = "The restore ended with an error; the SLM's log says why"
#: The code the page words each of this module's own sentences by; what a restore itself says has none.
_CODES = {
    _RESTARTED: "restarted",
    _STOPPED: "stopped",
    _UNRECORDED: "unrecorded",
    _STARTED: "running",
    _NODE_GONE: "node_gone",
    _ERRORED: "errored",
}


class RestoreRecord(BaseModel):
    """One restore, as the Backups page shows it."""

    job_id: str
    backup_id: str
    node_id: str
    state: str  # running, succeeded, failed or interrupted
    message: str
    code: str | None = None  # set when the message is one of the fixed sentences above
    started_at: datetime
    ended_at: datetime | None = None


class RestoreRecordList(BaseModel):
    """The latest restores, newest first."""

    restores: list[RestoreRecord]


def _is_restore():
    return and_(NodeEvent.event_type == RESTORE_EVENT_TYPE, NodeEvent.event_id.startswith(_ID_PREFIX))


def outside_restore_records():
    """The condition a clean-up of ``node_events`` adds so that it removes no restore's record (#24387)."""
    return ~_is_restore()


def _restore_rows():
    return select(NodeEvent).where(_is_restore())


async def _row(db: AsyncSession, job_id: str) -> NodeEvent | None:
    result = await db.execute(_restore_rows().where(NodeEvent.event_id == f"{_ID_PREFIX}{job_id}"))
    return result.scalar_one_or_none()


def _end(row: NodeEvent, state: str, message: str) -> None:
    """Bring *row* to its end; the caller commits. ``details`` is replaced, not changed, so that it is saved."""
    ended_at = datetime.now(timezone.utc).isoformat()
    row.details = {**row.details, "state": state, "ended_at": ended_at, "code": _CODES.get(message)}
    row.message = redact_text(message)


async def _record_end(job_id: str, state: str, message: str) -> None:
    """Write how the restore *job_id* ended, in a session of its own; never raises over the restore's outcome."""
    from services.database import db_service

    try:
        async with db_service.session() as db:
            row = await _row(db, job_id)
            if row is None:
                logger.error("Restore %s ended as %s and its record is gone: %s", job_id, state, redact_text(message))
                return
            _end(row, state, message)
            await db.commit()
    except Exception:
        logger.exception("Could not record that restore %s ended as %s: %s", job_id, state, redact_text(message))


async def _open_record(db: AsyncSession, job_id: str, backup_id: str, node_id: str) -> None:
    db.add(
        NodeEvent(
            event_id=f"{_ID_PREFIX}{job_id}",
            node_id=node_id,
            event_type=RESTORE_EVENT_TYPE,
            severity=Severity.INFO.value,
            message=_STARTED,
            details={"backup_id": backup_id, "state": RUNNING, "ended_at": None, "code": _CODES[_STARTED]},
        )
    )
    await db.commit()


async def _restore(job_id: str, backup_id: str, node_id: str, ended: list[tuple[str, str]]) -> None:
    """Run the restore and put (state, message) into *ended*; nothing when it has no record and so must not run.

    A list, not a return value: what the restore did stays known when leaving the session raises or is cancelled.
    """
    from services.backup import backup_service
    from services.database import db_service

    async with db_service.session() as db:
        if await _row(db, job_id) is None:
            return
        node = (await db.execute(select(Node).where(Node.node_id == node_id))).scalar_one_or_none()
        if not node:
            ended.append((FAILED, _NODE_GONE))
            return
        success, message = await backup_service.execute_restore(db, backup_id, node)
        ended.append((SUCCEEDED if success else FAILED, message))


async def _finish(job_id: str, state: str, message: str) -> None:
    """Say in the log how the restore ended, then record it."""
    log = logger.info if state == SUCCEEDED else logger.error
    log("Restore %s %s: %s", job_id, state, redact_text(message))
    await _record_end(job_id, state, message)


async def run_restore(job_id: str, backup_id: str, node_id: str, recorded: asyncio.Event) -> None:
    """The restore's job: wait for its record, restore, and record how it ended."""
    ended: list[tuple[str, str]] = []
    try:
        await recorded.wait()
        logger.info("Running restore %s from backup %s to node %s", job_id, backup_id, node_id)
        await _restore(job_id, backup_id, node_id, ended)
        if ended:
            await _finish(job_id, *ended[0])
        else:
            logger.error("Restore %s was not run: it has no record", job_id)
    except asyncio.CancelledError as cancelled:  # the server is stopping; after Redis was stopped it says how it ended
        state = SUCCEEDED if isinstance(cancelled, backup_jobs.RestoreDone) else INTERRUPTED
        await _finish(job_id, *(ended[0] if ended else (state, str(cancelled) or _STOPPED)))
        raise
    except Exception:
        await _finish(job_id, *(ended[0] if ended else (FAILED, _ERRORED)))
        raise


async def start_recorded_restore(db: AsyncSession, backup_id: str, node_id: str, start: Callable) -> str | None:
    """Start a restore and record it as running; its job id, or None when the node or backup is taken."""
    job_id = str(uuid.uuid4())[:16]
    recorded = asyncio.Event()
    job = functools.partial(run_restore, job_id, backup_id, node_id, recorded)
    if not backup_jobs.start_restore(backup_id, node_id, job, start, job_id):
        return None
    try:
        await _open_record(db, job_id, backup_id, node_id)
    finally:
        recorded.set()  # without a record the job ends without restoring
    return job_id


async def _answer(db: AsyncSession, row: NodeEvent) -> RestoreRecord:
    state, message, code = row.details["state"], row.message, row.details.get("code")  # older rows have no code
    if state == RUNNING and not backup_jobs.restore_job_running(row.event_id.removeprefix(_ID_PREFIX)):
        await db.refresh(row)  # its job has ended, so whatever it wrote is committed by now
        state, message, code = row.details["state"], row.message, row.details.get("code")
        if state == RUNNING:
            state, message, code = INTERRUPTED, _UNRECORDED, _CODES[_UNRECORDED]
    return RestoreRecord(
        job_id=row.event_id.removeprefix(_ID_PREFIX),
        backup_id=row.details["backup_id"],
        node_id=row.node_id,
        state=state,
        message=message,
        code=code,
        started_at=row.created_at,
        ended_at=row.details["ended_at"],
    )


async def list_restores(db: AsyncSession, limit: int) -> RestoreRecordList:
    """The latest *limit* restores, newest first."""
    result = await db.execute(_restore_rows().order_by(NodeEvent.id.desc()).limit(limit))
    return RestoreRecordList(restores=[await _answer(db, row) for row in result.scalars().all()])


async def mark_restores_interrupted(db: AsyncSession) -> int:
    """Mark the restores still ``running`` whose job is not in this process as interrupted; how many (#24387)."""
    query = _restore_rows().where(NodeEvent.details["state"].as_string() == RUNNING)
    rows = (await db.execute(query)).scalars().all()
    orphaned = [row for row in rows if not backup_jobs.restore_job_running(row.event_id.removeprefix(_ID_PREFIX))]
    for row in orphaned:
        _end(row, INTERRUPTED, _RESTARTED)
    await db.commit()
    return len(orphaned)
