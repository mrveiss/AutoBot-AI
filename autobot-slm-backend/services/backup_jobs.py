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

A backup that is being removed is held as well (#24427), so that no restore of it is accepted while its file goes.
The restore route holds its own question from before it reads the row, and a removal is refused meanwhile: a delete
can neither start nor finish between what the route saw and the restore's hold.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Coroutine, Iterator
from typing import TYPE_CHECKING

from status_enums import BackupServiceType

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.database import Backup


class RestoreDone(asyncio.CancelledError):
    """A restore was told to end after its data was in place and checked; the text says how it ended (#24387)."""


#: How the task of a restore is named; its job id follows.
_RESTORE_TASK = "restore:"
_BACKUP_ON = "backup-on"
_RESTORE_ASKED = "restore-asked"
#: Backup ids, the two holds of each restore (:func:`_restore_holds`), one per backup being removed,
#: (``_BACKUP_ON``, node, backup id), and (``_RESTORE_ASKED``, backup id, one object per question).
_held: set[str | tuple] = set()
_REMOVAL_OF = "removal-of:"
#: How many removals have begun in this process; it tells whether one began during a look at the rows.
_removals_begun = 0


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


def removal_running(backup_id: str) -> bool:
    """Whether *backup_id* is being removed, by a delete or by retention."""
    return f"{_REMOVAL_OF}{backup_id}" in _held


def removals() -> tuple[int, set[str]]:
    """(how many removals have begun, the ids being removed now).

    A look at the rows that awaits reads this before, and holds only if the count is the same after it.
    """
    leaving = (hold for hold in _held if isinstance(hold, str) and hold.startswith(_REMOVAL_OF))
    return _removals_begun, {hold.removeprefix(_REMOVAL_OF) for hold in leaving}


def _restore_asked_for(backup_id: str) -> bool:
    return any(hold[:2] == (_RESTORE_ASKED, backup_id) for hold in _held)


@contextlib.contextmanager
def removing(backup_id: str) -> Iterator[bool]:
    """Hold *backup_id* for its removal. False, and nothing held, while it is being removed or restored.

    No await between the question and the hold. Leave the block only when file and row are gone, or will stay.
    """
    global _removals_begun
    if removal_running(backup_id) or restore_running(backup_id) or _restore_asked_for(backup_id):
        yield False
        return
    hold = f"{_REMOVAL_OF}{backup_id}"
    _held.add(hold)
    _removals_begun += 1
    try:
        yield True
    finally:
        _held.discard(hold)


@contextlib.contextmanager
def restore_asked(backup_id: str) -> Iterator[bool]:
    """Hold off a removal while a restore of *backup_id* is looked at; False while one is running already.

    Enter BEFORE reading the row. Several questions about one backup may be held at once.
    """
    if removal_running(backup_id):
        yield False
        return
    hold = (_RESTORE_ASKED, backup_id, object())
    _held.add(hold)
    try:
        yield True
    finally:
        _held.discard(hold)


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
    """Hand a restore to *start*; False, and nothing started, while the node has one, or a Redis backup, already,
    or while the backup is being removed.

    Not a coroutine on purpose: nothing else runs between the question and the hold.
    """
    holds = _restore_holds(backup_id, node_id)
    if removal_running(backup_id) or not _held.isdisjoint(holds) or _node_has_backup(node_id):
        return False
    _held.update(holds)
    try:
        _start_held(holds, job, start, f"{_RESTORE_TASK}{job_id}")
    except BaseException:
        _held.difference_update(holds)
        raise
    return True


def restore_job_running(job_id: str) -> bool:
    """Whether the task of the restore *job_id* is in this process and has not ended (#24387)."""
    return any(task.get_name() == f"{_RESTORE_TASK}{job_id}" for task in asyncio.all_tasks())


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
