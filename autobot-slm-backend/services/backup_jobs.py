# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which backups and nodes a job of this process is working on (#24267, #24367).

A ``pending`` row looks the same whether its job is about to run or was lost with
the process that scheduled it. The job is an asyncio task of this process, so the
set below answers exactly that question: after a restart it is empty, and so is
the set of tasks. The SLM runs as one uvicorn process (no ``--workers``).

A restore is held in the same set, by the backup it reads and by the node it writes to: the one keeps the file
from being removed, the other keeps a second restore away. A Redis backup holds its node as well. The two must not
overlap: the backup would save the restored data, which may be taken out again, and pass for one of the node's own.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING

from status_enums import BackupServiceType

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.database import Backup

#: How the task of a restore is named; its job id follows.
_RESTORE_TASK = "restore:"
_BACKUP_ON = "backup-on"
#: Backup ids, the two holds of each restore (:func:`_restore_holds`), and (``_BACKUP_ON``, node, backup id).
_held: set[str | tuple[str, str, str]] = set()


def _restore_holds(backup_id: str, node_id: str) -> tuple[str, str]:
    return f"restore-of:{backup_id}", f"restore-on:{node_id}"


def may_still_start(backup_id: str) -> bool:
    """Whether a job of this process holds *backup_id*.

    Ask BEFORE reading the row. An id is held from before its row is visible until
    its job has ended and is never held again, so "not held" means the read that
    follows is final.
    """
    return backup_id in _held


def restore_running(backup_id: str) -> bool:
    """Whether a restore of *backup_id* is under way, or about to start."""
    return f"restore-of:{backup_id}" in _held


def node_has_restore(node_id: str) -> bool:
    """Whether a restore to *node_id* is under way, or about to start. Asked by a job that holds the node itself."""
    return f"restore-on:{node_id}" in _held


def _node_has_backup(node_id: str) -> bool:
    return any(hold[:2] == (_BACKUP_ON, node_id) for hold in _held)


def _start_held(
    holds: tuple[str | tuple[str, str, str], ...],
    job: Callable[[], Coroutine],
    start: Callable[..., asyncio.Future],
    name: str,
) -> None:
    """Hand *job* to *start* and give *holds* up when its task has ended.

    The task does that and not the job: one cancelled before its first step never runs a line of the job.
    """
    task = start(job(), name=name)
    task.add_done_callback(lambda _: _held.difference_update(holds))


def start_restore(
    backup_id: str, node_id: str, job: Callable[[], Coroutine], start: Callable[..., asyncio.Future], job_id: str
) -> bool:
    """Hand a restore to *start*; False, and nothing started, while the node has one, or a Redis backup, already.

    Not a coroutine on purpose: nothing else runs between the question and the hold.
    """
    holds = _restore_holds(backup_id, node_id)
    if not _held.isdisjoint(holds) or _node_has_backup(node_id):
        return False
    _held.update(holds)
    try:
        _start_held(holds, job, start, f"{_RESTORE_TASK}{job_id}")
    except BaseException:
        _held.difference_update(holds)
        raise
    return True


def running_restores() -> list[tuple[asyncio.Task, str]]:
    """Each restore's task with the line to log once it has stopped, for ``cancel_and_wait`` at shutdown.

    A cancelled restore starts Redis again before it ends, so the shutdown has to wait for it.
    """
    tasks = (task for task in asyncio.all_tasks() if task.get_name().startswith(_RESTORE_TASK))
    return [(task, f"Restore stopped with the server: {task.get_name()}") for task in tasks]


async def commit_and_start(
    db: "AsyncSession", backup: "Backup", job: Callable[[], Coroutine], start: Callable[..., asyncio.Future]
) -> None:
    """Commit the pending *backup* and hand its job to *start*, holding the id from before the commit.

    One of Redis holds its node too. It is accepted during a restore there; its job then fails it at once, and the
    reason is in its entry.
    """
    backup_id = backup.backup_id
    on_node = [(_BACKUP_ON, backup.node_id, backup_id)] if backup.service_type == BackupServiceType.REDIS.value else []
    holds = (backup_id, *on_node)
    _held.update(holds)
    try:
        db.add(backup)
        await db.commit()
        await db.refresh(backup)
        _start_held(holds, job, start, f"backup:{backup_id}")
    except BaseException:
        _held.difference_update(holds)
        raise
