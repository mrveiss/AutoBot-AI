# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a playbook run on a node must respect: other runs there, and roles that change meanwhile (#24076).

A deployment takes minutes. It used to write the node's roles from the record it had read at the start, so a role
that somebody assigned or removed meanwhile was put back to what it had been.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from weakref import WeakValueDictionary

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from models.database import Node

logger = get_logger(__name__)

# A lock lives as long as a run holds it or waits for it. The SLM is one process, so its own memory is enough.
_locks: WeakValueDictionary[tuple[asyncio.AbstractEventLoop, str], asyncio.Lock] = WeakValueDictionary()


@asynccontextmanager
async def node_turn(db: AsyncSession, node: Node) -> AsyncIterator[None]:
    """One run at a time on *node*: wait for the one that is on it, then read the node anew.

    The new read matters: a role deployment tells its clean-up which roles the node has. For the same reason a run
    commits its own change of the roles before its turn ends. Do not take a turn inside another one on the same node:
    it would wait for itself.
    """
    lock = _locks.setdefault((asyncio.get_running_loop(), node.node_id), asyncio.Lock())
    if lock.locked():
        logger.info("A run on node %s waits for the one before it", node.node_id)
    async with lock:
        await db.refresh(node)
        await db.commit()  # so that no transaction stays open for the minutes of the run
        yield


async def change_declared_roles(
    db: AsyncSession, node_id: str, *, add: Iterable[str] | None = (), remove: Iterable[str] | None = ()
) -> None:
    """Add and remove these roles; every other role stays as it is stored. The caller commits.

    The row is read anew and stays locked until that commit, so neither this session's older copy nor another
    writer's change gets lost.
    """
    stored = select(Node).where(Node.node_id == node_id).with_for_update().execution_options(populate_existing=True)
    node = (await db.execute(stored)).scalar_one_or_none()
    if node is None:
        logger.warning("The roles of node %s were not changed: the node is gone", node_id)
        return
    dropped = set(remove or ())
    node.roles = list(dict.fromkeys([*(role for role in node.roles or () if role not in dropped), *(add or ())]))


async def move_declared_roles(
    db: AsyncSession, *, source: str, leaving: Iterable[str] | None, target: str, joining: Iterable[str] | None
) -> None:
    """Take *leaving* from the node *source* and give *joining* to the node *target*. The caller commits.

    The two rows are locked in the order of their names, so two moves in opposite directions cannot block each other.
    """
    for node_id in sorted((source, target)):
        if node_id == source:
            await change_declared_roles(db, node_id, remove=leaving)
        else:
            await change_declared_roles(db, node_id, add=joining)
