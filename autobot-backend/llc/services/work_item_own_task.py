# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A person moves their own task freely (#20508, maintainer decision).

Their own means they created it or it is assigned to them. Every other task, and every agent,
keeps the transition rules in ``work_item_service``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value, delete_if_value
from security.named_company import parse_uuid

from ..exceptions import PublicMessageMixin
from ..models.enums import AssigneeType, WorkItemStatus
from ..models.work_item import LLCWorkItem
from .after_commit import defer_until_commit
from .company_os.errors import CompanyOsError, CompanyOsNotFound

logger = get_logger(__name__)

_CHECKOUT_KEY_PREFIX = "llc:checkout:"
_WAITING_ON_REVIEWER = "This task is waiting on its reviewer, who decides whether it is done"


def checkout_fence_key(item_id: uuid.UUID | str) -> str:
    """The Redis key of a work item's checkout fence."""
    return f"{_CHECKOUT_KEY_PREFIX}{item_id}"


def _past_its_reviewer(item: LLCWorkItem, acting_user: uuid.UUID, new_status: Optional[WorkItemStatus]) -> bool:
    """An item in review, with a reviewer who is someone else, is not finished by moving it to done."""
    reviewer = item.reviewer_user_id
    return (
        new_status == WorkItemStatus.DONE
        and item.status == WorkItemStatus.IN_REVIEW
        and reviewer is not None
        and reviewer != acting_user
    )


class InvalidTransition(PublicMessageMixin, Exception):
    """Raised when a status transition is not permitted."""


class CheckoutConflict(PublicMessageMixin, Exception):
    """Raised when a work item is held by someone else: another agent, or a person (#20521).

    Public: the holder is a member or agent of the company the caller is already authorised for, and
    telling the caller who holds the item is the route's contract.
    """


def locked_item_query(work_item_id: str, company_id: object) -> Select:
    """The company's item under its row lock, read fresh even when this session already holds a copy of it (#21645).

    A caller with a change on the item it has not flushed must flush first: this read would drop it.
    """
    query = select(LLCWorkItem).where(
        LLCWorkItem.id == uuid.UUID(work_item_id), LLCWorkItem.company_id == parse_uuid(company_id)
    )  # no company, or a malformed one, matches no row
    query = query.with_for_update()
    return query.execution_options(populate_existing=True)


def refuse_past_reviewer(item: LLCWorkItem, acting_user: Optional[uuid.UUID], new_status: WorkItemStatus) -> None:
    """A person can't finish a task waiting on someone else's review; that reviewer decides (#20508).

    Applies to people only: *acting_user* is None for any other credential, which keeps its own rules.
    """
    if acting_user is not None and _past_its_reviewer(item, acting_user, new_status):
        raise InvalidTransition(_WAITING_ON_REVIEWER)


def refuse_unheld_agent_move(item: LLCWorkItem, agent_id: Optional[str], is_agent: bool) -> None:
    """An agent changes the status only of an item it holds, and never past the reviewer named on it (#21586).

    *agent_id* is the agent's node (``None`` for a credential that names an agent with no node, which holds
    nothing); *is_agent* False is any other caller, whose rules are its own. An item the agent does not hold
    answers exactly as a missing one, so the refusal does not reveal whether it exists. One it holds that waits
    on a named reviewer is refused: that person decides.
    """
    if not is_agent:
        return
    if agent_id is None or item.assignee_agent_id is None or str(item.assignee_agent_id) != agent_id:
        raise CompanyOsNotFound(f"Work item {item.id} not found")
    if item.status == WorkItemStatus.IN_REVIEW and item.reviewer_user_id is not None:
        raise InvalidTransition(_WAITING_ON_REVIEWER)


def is_own_task(
    item: LLCWorkItem, acting_user: Optional[uuid.UUID], new_status: Optional[WorkItemStatus] = None
) -> bool:
    """Whether *acting_user*, the verified caller, may move this task freely.

    They created it or are assigned it -- except that moving it from review to done past a reviewer
    who is someone else keeps the normal rules (#20508). A blocked task with blockers stays free.
    """
    if acting_user is None or acting_user not in (item.created_by_user_id, item.assignee_user_id):
        return False
    return not _past_its_reviewer(item, acting_user, new_status)


def stamp_status(item: LLCWorkItem, new_status: WorkItemStatus, now: datetime, *, own: bool = False) -> None:
    """Set the status and its timestamps; a move by the owner also clears what no longer holds."""
    if item.status == WorkItemStatus.DONE and new_status != WorkItemStatus.DONE:
        item.completed_at = None  # a reopened task is no longer completed
    item.status = new_status
    if own:
        item.completed_at = None
        item.cancelled_at = None
        if new_status != WorkItemStatus.IN_PROGRESS:  # a run holding it no longer has it
            item.checkout_run_id = None
            item.checkout_locked_at = None
    if new_status == WorkItemStatus.IN_PROGRESS and item.started_at is None:
        item.started_at = now
    elif new_status == WorkItemStatus.DONE:
        item.completed_at = now
        item.checkout_run_id = None
        item.checkout_locked_at = None
    elif new_status == WorkItemStatus.CANCELLED:
        item.cancelled_at = now


STATUS_TIMES = ("started_at", "completed_at", "cancelled_at")


def create_assignee_type(assignee_user_id: Optional[str], assignee_agent_id: Optional[str]) -> Optional[str]:
    """The discriminator a new item stores for its assignee, or ``None`` when unassigned (GH#13937).

    Mirrors ``update()``'s single-assignee invariant: an assignee id must not land with a NULL discriminator
    (``_assignee_display()`` would report the item unassigned). ``status`` and ``status_times`` on ``create`` are for
    a restore: an import records an item as it was.
    """
    if assignee_user_id:
        return AssigneeType.USER.value
    return AssigneeType.AGENT.value if assignee_agent_id else None


def restore_status(
    item: LLCWorkItem, status: WorkItemStatus, now: datetime, exported: Optional[Dict[str, datetime]] = None
) -> None:
    """Record a restored (imported) item at *status*: stamped as a move would, then the exported times win (#21345)."""
    stamp_status(item, status, now)
    for name in STATUS_TIMES:
        if exported and exported.get(name) is not None:
            setattr(item, name, exported[name])


def other_checkout_holder(item: LLCWorkItem, agent_id: str) -> Optional[str]:
    """Who holds *item* instead of agent *agent_id*, read under the row lock: another agent or a person.

    A person's claim leaves ``checkout_run_id`` empty, so the claim stamp is what an agent checkout must respect.
    """
    if item.checkout_run_id is not None and str(item.assignee_agent_id) != agent_id:
        return f"agent {item.assignee_agent_id}"
    if item.assignee_user_id is not None and item.checkout_locked_at is not None:
        return f"user {item.assignee_user_id}"
    return None


def claim_conflict_holder(item: LLCWorkItem, user_id: str) -> Optional[str]:
    """Who holds *item* instead of person *user_id*, read under the row lock: a live agent or another person."""
    if item.assignee_agent_id is not None and (holder := other_checkout_holder(item, user_id)):
        return holder if holder.startswith("agent ") else None
    if item.assignee_user_id is not None and str(item.assignee_user_id) != user_id:
        return f"user {item.assignee_user_id}"
    return None


def refuse_release(item: LLCWorkItem, agent_id: str, run_id: Optional[str] = None) -> None:
    """Refuse a release by *agent_id* of an item it does not hold, read under the row lock.

    A *run_id* the caller sends must be the checkout generation on the row, so a release replayed from an earlier
    checkout cannot end a later one (#21499); omitted, the release goes by the generation read here.

    A person's checkout is not an agent's to release (#20521, interim: who may act as a named agent is still open).
    """
    if item.assignee_user_id is not None:
        raise CheckoutConflict(
            f"Work item {item.id} is held by user {item.assignee_user_id}; an agent cannot release it"
        )
    if item.assignee_agent_id and str(item.assignee_agent_id) != agent_id:
        raise CompanyOsError(f"Agent {agent_id} does not hold checkout for work item {item.id}")
    if run_id is not None and run_id != item.checkout_run_id:
        raise CheckoutConflict(f"Work item {item.id} is not checked out in run {run_id!r}; it was not released")


def stamp_agent_checkout(item: LLCWorkItem, agent_id: str, run_id: Optional[str], work_intent: Optional[str]) -> None:
    """Record an agent's checkout on the locked row and start the item if it was waiting."""
    now = datetime.now(timezone.utc)
    item.checkout_run_id = run_id or str(uuid.uuid4())
    item.checkout_locked_at = now
    item.assignee_agent_id = uuid.UUID(agent_id)
    # Single-assignee invariant (#10532): `update()` enforced it, `checkout` did not (#15964).
    item.assignee_user_id = None
    item.assignee_type = AssigneeType.AGENT.value
    # GH#9532 -- persist intent for audit; clearing it when work_intent is absent is deliberate.
    item.checkout_intent = work_intent
    item.version += 1
    if item.status in (WorkItemStatus.BACKLOG, WorkItemStatus.READY):
        item.status = WorkItemStatus.IN_PROGRESS
        item.started_at = item.started_at or now


_FENCE_GENERATION_SEP = "#"


def ensure_fence_safe_agent_id(agent_id: str) -> str:
    """Return *agent_id* unchanged, or raise ValueError when it carries the generation separator (#21083).

    ``fence_agent`` splits on the first separator, so an id carrying one would name the wrong holder. The
    request model runs this before the service call, so the caller gets a validation error (422).
    """
    if _FENCE_GENERATION_SEP in agent_id:
        raise ValueError(
            f"agent id {agent_id!r} must not contain {_FENCE_GENERATION_SEP!r}: it separates the fence generation"
        )
    return agent_id


def canonical_agent_id(agent_id: str) -> str:
    """*agent_id* as the canonical UUID string (lower case, hyphenated); ``ValueError`` when it is not a UUID.

    The checkout row stores the agent as a UUID and every release compares ``str(UUID)``, so a fence written from
    an uppercase, unhyphenated or ``urn:`` spelling would name a holder no release could match (#19631). Applied
    once, where a request names the agent (``FenceSafeAgentId``); every other caller passes ``str(UUID)`` already.
    """
    return str(uuid.UUID(agent_id))


def checkout_fence_value(agent_id: str, run_id: Optional[str]) -> str:
    """The fence value of one agent checkout: the agent id tagged with the checkout generation (``checkout_run_id``).

    The tag lets a release deferred from an earlier transition compare-and-delete only its own generation, so it
    cannot drop the fence the same agent took by checking out again.
    """
    ensure_fence_safe_agent_id(agent_id)
    return f"{agent_id}{_FENCE_GENERATION_SEP}{run_id}" if run_id else agent_id


async def fence_refusal(get: Any, session: AsyncSession, item_id: str, company_id: str, holder: str) -> Exception:
    """The refusal for a fence *holder* keeps: only the item's own company learns that it is held, and by whom."""
    if await get(session, item_id, company_id=company_id) is None:
        return CompanyOsNotFound(f"Work item {item_id} not found")
    return CheckoutConflict(f"Work item {item_id} is already held by {holder}")


async def drop_fence(redis: Any, key: str, value: str, acquired: bool) -> None:
    """Take back a fence THIS call acquired, while it still names *value*; a fence it did not take is left alone."""
    if acquired:
        await delete_if_value(redis, key, value)


async def drop_fence_of_generation(
    redis: Any, key: str, generation: Optional[str], agent_id: Optional[str] = None
) -> None:
    """Delete the fence at *key* only while it carries checkout generation *generation* (``None``: an untagged one).

    The one "drop the fence of this generation" (#21499): the holder is read from the fence, and the delete is a
    compare-and-delete on the value just read, so a newer checkout landing in between keeps its fence. With
    *agent_id*, the fence must also name that agent, compared canonically so a fence written under a raw spelling
    still matches its own agent. Without it, any holder of that generation is dropped (an item reassigned while
    checked out still carries the fence its first holder wrote).
    """
    value = decode_redis_value(await redis.get(key))
    if value is None or fence_generation(value) != generation:
        return
    if agent_id is None or fence_agent(value) == agent_id:
        await delete_if_value(redis, key, value)


async def release_agent_fence(item_id: Any, agent_id: str, generation: Optional[str]) -> None:
    """Delete the item's fence only while it names *agent_id* in checkout generation *generation* (#19631).

    The release of a checkout that is already committed, so the fence read here is compared with the generation the
    locked row held (``None``: an untagged fence) and removed by its exact value: the same agent's NEXT checkout
    carries another generation and is kept, and so is another holder's. The agent is compared canonically, so a
    fence written before requests were canonicalised under a raw spelling still matches its own agent. A Redis
    failure is logged and never raised: the fence expires on its TTL.
    """
    try:
        redis = await get_async_redis_client()
        if redis is None:
            return
        await drop_fence_of_generation(redis, checkout_fence_key(item_id), generation, agent_id)
    except Exception:
        logger.warning("Checkout fence of work item %s was not released; it expires on its TTL", item_id, exc_info=True)


def release_checkout(session: AsyncSession, item: LLCWorkItem, agent_id: str) -> None:
    """Clear the checkout on the locked row and drop its fence once the caller's commit lands.

    The generation is read while the row lock is held, so the drop names the checkout released, never a later one.
    """
    item_id, generation = item.id, item.checkout_run_id
    item.checkout_run_id = None
    item.checkout_locked_at = None
    item.version += 1
    defer_until_commit(
        session, lambda: release_agent_fence(item_id, agent_id, generation), f"release checkout fence of {item_id}"
    )


def fence_agent(value: str) -> str:
    """The agent id a fence value names, whatever generation it carries, as a canonical UUID when it is one.

    A fence written before requests were canonicalised (#19631) can carry a raw spelling of the same agent.
    """
    agent = value.split(_FENCE_GENERATION_SEP, 1)[0]
    try:
        return canonical_agent_id(agent)
    except ValueError:
        return agent


def fence_generation(value: str) -> Optional[str]:
    """The checkout generation (the run id) a fence value carries, or ``None`` for an untagged one."""
    _agent, sep, generation = value.partition(_FENCE_GENERATION_SEP)
    return generation if sep else None


def _checkout_holder(item: LLCWorkItem) -> Optional[str]:
    """The item's fence value: ``user:<id>`` for a claim, the generation-tagged agent id for a checkout."""
    if item.assignee_user_id:
        return f"user:{item.assignee_user_id}"
    if not item.assignee_agent_id:
        return None
    return checkout_fence_value(str(item.assignee_agent_id), item.checkout_run_id)


async def _delete_fence(item_id: uuid.UUID, holder: str) -> None:
    """Delete the fence while it still names *holder*. A Redis failure is logged: the fence expires on its TTL."""
    try:
        redis = await get_async_redis_client()
        if redis is not None:
            await delete_if_value(redis, checkout_fence_key(item_id), holder)
    except Exception:
        logger.warning("Checkout fence of work item %s was not released; it expires on its TTL", item_id, exc_info=True)


def stamp_and_release(
    session: AsyncSession, item: LLCWorkItem, new_status: WorkItemStatus, now: datetime, *, own: bool = False
) -> None:
    """:func:`stamp_status`, and drop the checkout fence with the checkout it clears, while it names the holder.

    A fence left behind refuses every other checkout until it expires. It is released after the caller's commit:
    a rollback keeps the row naming the holder, so the fence must still stand. A failed release is logged and
    the fence expires on its TTL, so it can never fail the transition.
    """
    held = item.checkout_locked_at is not None
    holder = _checkout_holder(item)
    stamp_status(item, new_status, now, own=own)
    if held and holder is not None and item.checkout_locked_at is None:
        item_id = item.id
        defer_until_commit(session, lambda: _delete_fence(item_id, holder), f"release checkout fence of {item_id}")
