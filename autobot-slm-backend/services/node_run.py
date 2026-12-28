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
async def node_turn(db: AsyncSession, node: Node | None) -> AsyncIterator[None]:
    """One run at a time on *node*: wait for the one that is on it, then read the node anew.

    The new read matters: a role deployment tells its clean-up which roles the node has. For the same reason a run
    commits its own change of the roles before its turn ends. Do not take a turn inside another one on the same node:
    it would wait for itself.
    """
    if node is None:
        raise RuntimeError("the node is gone")
    lock = _locks.setdefault((asyncio.get_running_loop(), node.node_id), asyncio.Lock())
    if lock.locked():
        logger.info("A run on node %s waits for the one before it", node.node_id)
    async with lock:
        await db.refresh(node)
        await db.commit()  # so that no transaction stays open for the minutes of the run
        yield


async def _stored_nodes(db: AsyncSession, *node_ids: str) -> dict[str, Node]:
    """The nodes as they are stored now, locked until the commit.

    Locked in the order of their names, so two runs cannot block each other. A node that is gone is an error before
    anything is changed: its roles would otherwise leave one node and arrive nowhere.
    """
    nodes = {}
    for node_id in sorted(set(node_ids)):
        stored = select(Node).where(Node.node_id == node_id).with_for_update().execution_options(populate_existing=True)
        nodes[node_id] = (await db.execute(stored)).scalar_one_or_none()
        if nodes[node_id] is None:
            raise RuntimeError(f"node {node_id} is gone, so its roles were not changed")
    return nodes


def _change(node: Node, *, add: Iterable[str] | None = None, remove: Iterable[str] | None = None) -> None:
    dropped = set(remove or ())
    node.roles = list(dict.fromkeys([*(role for role in node.roles or () if role not in dropped), *(add or ())]))


async def change_declared_roles(
    db: AsyncSession, node_id: str, *, add: Iterable[str] | None = None, remove: Iterable[str] | None = None
) -> None:
    """Add and remove these roles; every other role stays as it is stored. The caller commits."""
    nodes = await _stored_nodes(db, node_id)
    _change(nodes[node_id], add=add, remove=remove)


async def move_declared_roles(
    db: AsyncSession, *, source: str, leaving: Iterable[str] | None, target: str, joining: Iterable[str] | None
) -> None:
    """Take *leaving* from the node *source* and give *joining* to the node *target*. The caller commits."""
    nodes = await _stored_nodes(db, source, target)
    _change(nodes[source], remove=leaving)
    _change(nodes[target], add=joining)
