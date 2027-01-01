# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which pending backups still have a job that may start them (#24267).

A ``pending`` row looks the same whether its job is about to run or was lost with
the process that scheduled it. The job is an asyncio task of this process, so the
set below answers exactly that question: after a restart it is empty, and so is
the set of tasks. The SLM runs as one uvicorn process (no ``--workers``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.database import Backup

_held: set[str] = set()


def may_still_start(backup_id: str) -> bool:
    """Whether a job of this process holds *backup_id*.

    Ask BEFORE reading the row. An id is held from before its row is visible until
    its job has ended and is never held again, so "not held" means the read that
    follows is final.
    """
    return backup_id in _held


async def _run_held(backup_id: str, job: Callable[[], Awaitable[None]]) -> None:
    """Run *job* and give the id up however it ends."""
    try:
        await job()
    finally:
        _held.discard(backup_id)


async def commit_and_start(
    db: "AsyncSession", backup: "Backup", job: Callable[[], Awaitable[None]], start: Callable[..., object]
) -> None:
    """Commit the pending *backup* and hand its job to *start*, holding the id from before the commit."""
    backup_id = backup.backup_id
    _held.add(backup_id)
    try:
        db.add(backup)
        await db.commit()
        await db.refresh(backup)
        start(_run_held(backup_id, job), name=f"backup:{backup_id}")
    except BaseException:
        _held.discard(backup_id)
        raise
