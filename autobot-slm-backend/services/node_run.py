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

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from models.database import Base, BlueGreenDeployment, BlueGreenStatus, Deployment, DeploymentStatus, Node, NodeRole

logger = get_logger(__name__)

# Where a deployment records, in its ``extra_data``, which roles the node got through it.
BROUGHT_ROLES = "brought_roles"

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
    await db.commit()  # a run that waits must not keep a database connection from the one it waits for
    lock = _locks.setdefault((asyncio.get_running_loop(), node.node_id), asyncio.Lock())
    if lock.locked():
        logger.info("A run on node %s waits for the one before it", node.node_id)
    async with lock:
        await db.refresh(node)
        await db.commit()  # so that no transaction stays open for the minutes of the run
        yield


@asynccontextmanager
async def move_turn(
    db: AsyncSession, *, source: Node | None, target: Node | None, roles: Iterable[str]
) -> AsyncIterator[None]:
    """A turn on both nodes, to move *roles* from *source* to *target*, which must still have them.

    Another run may have purged them from the target since they were deployed there; after the move no node would
    run them. The turns are taken in the order of the names, so two moves cannot wait for each other.
    """
    if source is None or target is None or source.node_id == target.node_id:
        raise RuntimeError("a move needs two nodes, and one of them is gone")
    first, second = sorted((source, target), key=lambda node: node.node_id)
    async with node_turn(db, first), node_turn(db, second):
        await db.refresh(target)
        await db.commit()
        if lost := sorted(set(roles) - set(target.roles or ())):
            raise RuntimeError(f"node {target.node_id} no longer has: {', '.join(lost)}")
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
) -> list[str]:
    """Add and remove these roles; every other role stays as it is stored. The caller commits.

    Returns the roles that the node did not have before.
    """
    node = (await _stored_nodes(db, node_id))[node_id]
    before = set(node.roles or ())
    _change(node, add=add, remove=remove)
    return [role for role in node.roles if role not in before]


async def _roles_assigned_since(db: AsyncSession, node_id: str, run: Deployment | BlueGreenDeployment) -> set[str]:
    """The roles that a person gave this node after *run* was asked for: they are no longer the run's to take away."""
    by_hand = (NodeRole.assignment_type == "manual") & (NodeRole.created_at > run.created_at)
    found = await db.execute(select(NodeRole.role_name).where(NodeRole.node_id == node_id, by_hand))
    return set(found.scalars())


async def _roles_another_run_needs(db: AsyncSession, node_id: str, run: Deployment | BlueGreenDeployment) -> set[str]:
    """The roles that another run put on this node after *run* was asked for, or is about to put there."""
    plain, moved = Deployment, BlueGreenDeployment
    waiting = plain.status.in_([DeploymentStatus.PENDING.value, DeploymentStatus.IN_PROGRESS.value])
    done_later = (plain.status == DeploymentStatus.COMPLETED.value) & (plain.completed_at > run.created_at)
    others = select(plain.deployment_id, plain.roles).where(plain.node_id == node_id, or_(waiting, done_later))
    own = getattr(run, "deployment_id", None)
    needed = {role for other, roles in await db.execute(others) if other != own for role in roles or ()}
    not_older = or_(moved.completed_at.is_(None), moved.completed_at > run.created_at)
    others = select(moved).where(
        moved.green_node_id == node_id, moved.status != BlueGreenStatus.ROLLED_BACK.value, not_older
    )
    for other in (await db.execute(others)).scalars():
        if other is not run:
            failed = other.status == BlueGreenStatus.FAILED.value
            needed |= {*(other.borrowed_roles or ()), *(() if failed else other.blue_roles or ())}
    return needed


async def roles_to_undo(db: AsyncSession, run: Deployment | BlueGreenDeployment) -> list[str]:
    """The roles to take away when *run* is undone: only what it certainly brought.

    Not one that the node had before it, one that a later run needs, or one that a person assigned since. A deployment
    from before this was recorded names only what it was asked for. Both nodes of a blue-green deployment are locked
    first, so that what a person assigns meanwhile is either seen here or comes after the caller's commit.
    """
    if isinstance(run, BlueGreenDeployment):
        await _stored_nodes(db, run.blue_node_id, run.green_node_id)
        node_id, brought = run.green_node_id, run.borrowed_roles
    else:
        node_id, brought = run.node_id, (run.extra_data or {}).get(BROUGHT_ROLES, run.roles)
    needed = await _roles_another_run_needs(db, node_id, run) | await _roles_assigned_since(db, node_id, run)
    return [role for role in brought or () if role not in needed]


async def undo_declared_roles(db: AsyncSession, run: Deployment) -> list[str]:
    """Take the roles that *run* brought from its node, and return those the node still had. The caller commits.

    The node is locked first, so that a run which ends meanwhile is seen.
    """
    node = (await _stored_nodes(db, run.node_id))[run.node_id]
    undone = [role for role in await roles_to_undo(db, run) if role in (node.roles or ())]
    _change(node, remove=undone)
    return undone


async def read_anew(db: AsyncSession, record: Base) -> None:
    """After an error: drop what was not committed, and read *record* again so that the error can be stored on it.

    Without this a database error would refuse the commit that is to record it.
    """
    await db.rollback()
    await db.refresh(record)


async def move_declared_roles(
    db: AsyncSession, *, source: str, leaving: Iterable[str] | None, target: str, joining: Iterable[str] | None
) -> None:
    """Take *leaving* from the node *source* and give *joining* to the node *target*. The caller commits."""
    nodes = await _stored_nodes(db, source, target)
    _change(nodes[source], remove=leaving)
    _change(nodes[target], add=joining)
