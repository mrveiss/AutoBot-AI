# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pending deletes of main-backend key copies an LLM-settings save dropped (#23200).

Deleting a copy in the main backend's vault is external: a rolled-back save cannot restore it, and a kept
provider could be left pointing at a copy that is gone. So the save only RECORDS the delete
(``record_pending``, in the save's own transaction); it is performed after the commit (``drain_pending``) and
the row cleared. A failed attempt leaves the row, retried by ``start_pending_copy_delete_worker`` every
``SLM_PENDING_COPY_DELETE_INTERVAL_SECONDS``. A 404 counts as removed, so every attempt is idempotent.

These are key copies the admin dropped in their own save: a user-initiated delete, not agent cleanup (#17038);
the row is its durable paper trail. It holds the copy id only, and the log line names no value or message.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

import aiohttp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from models.pending_backend_copy_delete import PendingBackendCopyDelete
from services import slm_vault
from user_management.services import vault_client

logger = get_logger(__name__)

#: Seconds between retry passes; registered in ``env_registry_slm_client`` (#23200).
RETRY_INTERVAL_SECONDS = env_int_clamped("SLM_PENDING_COPY_DELETE_INTERVAL_SECONDS", 60, min_v=5, max_v=86400)
#: Seconds a save waits for its post-commit pass; the rest is left to the worker (#23200). Registered in
#: ``env_registry_slm_client``. Not enforced against the admin client's request timeout (a frontend setting,
#: ``VITE_SLM_API_TIMEOUT_MS``, 30s by default): the 5s default sits well under it, and the clamp stops at 60s.
SAVE_DRAIN_BUDGET_SECONDS = env_int_clamped("SLM_PENDING_COPY_DELETE_SAVE_BUDGET_SECONDS", 5, min_v=1, max_v=60)
_ERROR_MAX = 255
#: A backend that cannot be reached or answers badly: the row is kept and the pass moves on to the next copy.
_TRANSPORT_ERRORS = (vault_client.VaultClientError, aiohttp.ClientError, asyncio.TimeoutError, OSError)
_save_pass: asyncio.Task | None = None  # the one in-flight pass a bounded save waits on; never a finished one
_rerun = False  # a save joined the in-flight pass: it drains once more before it ends
_drain_lock = asyncio.Lock()  # one pass at a time: the post-save drain and the worker must not race on a row


async def _all(db: AsyncSession) -> list[PendingBackendCopyDelete]:
    result = await db.execute(select(PendingBackendCopyDelete).order_by(PendingBackendCopyDelete.id))
    return list(result.scalars().all())


async def _remove(db: AsyncSession, row: PendingBackendCopyDelete) -> None:
    await db.delete(row)


async def _insert_absent(db: AsyncSession, copy_id: str, provider_name: str, actor: str | None) -> None:
    """INSERT the row unless one for *copy_id* exists: atomic, so two saves recording one copy never conflict.

    A check-then-add would let both saves see no row and the second insert hit the unique ``copy_id``, rolling back
    that save's other settings. ``ON CONFLICT DO NOTHING`` waits for a concurrent uncommitted insert and then skips;
    it neither commits nor touches the existing row.
    """
    # Local until #21208 scopes the SLM conftest's global ``sqlalchemy`` stub (not a package): tests load this by path.
    from sqlalchemy.dialects.postgresql import insert

    row = {"copy_id": copy_id, "provider_name": provider_name, "actor": actor, "attempts": 0}
    await db.execute(insert(PendingBackendCopyDelete).values(**row).on_conflict_do_nothing(index_elements=["copy_id"]))


async def record_pending(db: AsyncSession, copy_id: uuid.UUID, provider_name: str, actor: str | None) -> None:
    """Add the pending delete to *db*'s transaction; the caller's commit makes it durable (never commits here).

    Re-recording a copy already pending is a no-op, also when a concurrent save records it.
    """
    await _insert_absent(db, str(copy_id), provider_name, actor)


async def _fail(db: AsyncSession, row: PendingBackendCopyDelete, exc: Exception) -> None:
    row.attempts = (row.attempts or 0) + 1
    row.last_error = type(exc).__name__[:_ERROR_MAX]  # the type only: a message may carry a response body
    row.last_attempt_at = datetime.now(timezone.utc)
    await db.commit()
    logger.warning("pending backend-copy delete failed (attempt %d): %s", row.attempts, row.last_error)


def _audit_name(provider_name: str) -> str:
    """The vault name the provider's key is audited under: the one ``llm_secrets`` saved it as (#23200)."""
    from user_management.services.llm_secrets import _vault_name  # local: it imports the vault client as well

    return _vault_name(provider_name)


async def _attempt(db: AsyncSession, row: PendingBackendCopyDelete) -> bool:
    """Delete one copy, audit it ``delete``, and clear its row; on a failure of either keep the row (retried).

    The save audited this delete as ``delete-scheduled``; this is the entry that says it actually happened.
    """
    try:
        await vault_client.delete_backend_copy(uuid.UUID(row.copy_id))
        who = row.actor or slm_vault.SERVICE_ACTOR
        await slm_vault.record_legacy_delete(_audit_name(row.provider_name), who, store="main-backend")
    except _TRANSPORT_ERRORS as exc:  # CancelledError is a BaseException: it still propagates
        await _fail(db, row, exc)
        return False
    await _remove(db, row)
    await db.commit()
    logger.info("pending backend-copy delete done for provider=%s", row.provider_name)
    return True


async def drain_pending() -> int:
    """Attempt every pending delete once; return how many are still pending. Never raises on a backend failure."""
    from services.database import db_service

    async with _drain_lock, db_service.session() as db:
        rows = await _all(db)
        if rows and not vault_client.is_configured():  # nothing can be deleted without credentials; the rows wait
            logger.warning("pending backend-copy deletes wait: no vault credentials (%d pending)", len(rows))
            return len(rows)
        return [await _attempt(db, row) for row in rows].count(False)


async def _save_pass_run() -> None:
    """Drain, and again while a save joined after the table was read; clear the shared task as the pass ends.

    Nothing awaits between the ``_rerun`` check and the clear, so no save can join a pass that is already ending.
    """
    global _rerun, _save_pass
    try:
        while True:
            _rerun = False
            await drain_pending()
            if not _rerun:
                return
    finally:
        if _save_pass is asyncio.current_task():  # a replacement installed meanwhile is not ours to clear
            _save_pass = None


def _live_save_pass() -> asyncio.Task:
    """The pass a save waits on: the live one of this loop (asking it to run once more), else a new one."""
    global _rerun, _save_pass
    if _save_pass is not None and (_save_pass.done() or _save_pass.get_loop() is not asyncio.get_running_loop()):
        _save_pass = None  # finished, failed, or left by another (closed) loop: never reused
    if _save_pass is None:
        _save_pass = fire_and_forget(_save_pass_run(), name="pending-backend-copy-delete-drain")
    else:
        _rerun = True  # this save's row may be newer than the table read the live pass already made
    return _save_pass


async def drain_pending_quietly(bounded: bool = False) -> None:
    """The post-commit step of a save: a failure here is logged, never turned into a failed save.

    ``bounded`` (a save) waits at most ``SAVE_DRAIN_BUDGET_SECONDS``; the pass itself keeps running to the end of
    its current row, and rows not reached stay for the worker. Concurrent saves share one pass, which drains once
    more when a save joined it after its table read, so a slow backend never queues passes behind the lock.
    """
    try:
        if bounded:
            # shielded: running out of time stops the WAIT, never a delete between its audit and its row's removal
            await asyncio.wait_for(asyncio.shield(_live_save_pass()), SAVE_DRAIN_BUDGET_SECONDS)
        else:
            await drain_pending()
    except asyncio.TimeoutError:
        logger.warning("post-commit backend-copy delete pass out of time; the worker retries the rest")
    except Exception as exc:  # noqa: BLE001 -- the save committed; the rows stay and the worker retries them
        logger.error("post-commit backend-copy delete pass failed: %s", type(exc).__name__)


async def _worker_loop(interval: int) -> None:
    logger.info("pending backend-copy delete worker started (interval=%ds)", interval)
    while True:
        await drain_pending_quietly()
        await asyncio.sleep(interval)


def start_pending_copy_delete_worker(interval: int = RETRY_INTERVAL_SECONDS) -> asyncio.Task:
    """Start the retry worker; cancel the returned task on shutdown."""
    return asyncio.create_task(_worker_loop(interval))
