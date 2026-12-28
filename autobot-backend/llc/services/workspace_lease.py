# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Acquire, release and reclaim an agent workspace (#16818).

``LLCWorkspaceLease`` recorded what a workspace *is*; nothing took one, handed one
back, or took one away. This module is the domain operation the model was waiting
for, and #16817's sweep is its first caller.

Three things it keeps apart on purpose:

**Release is not reclaim.** A release is the system working -- a run ended and gave
its workspace back. A reclaim is the system recovering -- a deadline passed with
nobody there to hand anything back. Both write ``released_at``; only the reason
distinguishes them, which is why ``release_reason`` is never optional here even
though the column allows NULL.

**Freeing the slot is not removing the directory.** Reclaiming a lease returns
capacity immediately (AC5). Disposing of the directory requires evidence that the
work reached the remote, and lives in ``workspace_disposal`` (AC7). Keeping them in
one step would mean either the cap stays blocked whenever evidence is missing, or a
directory gets removed to satisfy the cap. The first re-creates the deadlock this
issue is about; the second is how work gets lost.

**Capacity is counted, not configured separately.** ``LLC_WORKSPACE_CAP`` bounds the
number of *live* leases, and expired ones stop counting the moment they are reclaimed
-- so the ceiling is a consequence of leases rather than a second limit that can
disagree with them (AC5).
"""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Sequence
from uuid import UUID, uuid5

from sqlalchemy import func, not_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.env_utils import env_int
from llc.models.workspace_lease import LLCWorkspaceLease

logger = logging.getLogger(__name__)

#: How long a workspace is leased for before it can be reclaimed without its holder: the default for a holder with
#: no run behind it (a chat session, which renews it while used). A RUN lease is granted longer than the run-stall
#: timeout instead (``llc.scheduler.run_workspace``, #23221): a lease that expired first would be reclaimed, and the
#: path granted to another agent, while the run it covers is still working -- the stall sweep must release first.
LEASE_TTL_SECONDS = env_int("LLC_WORKSPACE_LEASE_TTL_SECONDS", 4 * 60 * 60)

#: The ceiling the fleet hit on 2026-09-16. It bounds live leases, not directories:
#: a directory whose lease was reclaimed no longer occupies one of these.
WORKSPACE_CAP = env_int("LLC_WORKSPACE_CAP", 15)

#: The ceiling on live chat and user-terminal leases (#23105): a pool of its own, so sessions and heartbeat runs
#: never starve each other. ``WORKSPACE_CAP`` above bounds run leases only.
CHAT_WORKSPACE_CAP = env_int("LLC_CHAT_WORKSPACE_CAP", 50)
#: Owner prefixes that mark a lease as a session's (chat or user terminal) rather than a run's.
SESSION_OWNER_PREFIXES = ("chat:", "user:")

RECLAIM_REASON = "lease expired: reclaimed by the workspace sweep (#16818)"


class WorkspaceLeaseHeld(RuntimeError):
    """Raised when a path already carries a live lease."""


class WorkspaceHolderReleased(RuntimeError):
    """Raised when a renewal finds its holder no longer recorded on a live lease: another worker closed it (#23105)."""


class WorkspaceFenced(WorkspaceHolderReleased):
    """Raised when a renewal carries the generation of an earlier grant: the path was granted again since (#23221)."""


class WorkspaceCapacityExhausted(RuntimeError):
    """Raised when every workspace slot is held by a lease that has not expired.

    Distinct from ``WorkspaceLeaseHeld``: that one means *this* directory is busy,
    this one means the fleet is full. On 2026-09-16 the two were indistinguishable
    because neither existed -- the cap simply refused, and the reason had to be
    reconstructed by hand from a shell script's output.
    """


def _now(now: Optional[datetime] = None) -> datetime:
    return now or datetime.now(timezone.utc)


def live_lease_select(now: Optional[datetime] = None):
    """Leases that are held and not yet past their deadline."""
    return select(LLCWorkspaceLease).where(
        LLCWorkspaceLease.released_at.is_(None),
        LLCWorkspaceLease.expires_at > _now(now),
    )


def expired_lease_select(now: Optional[datetime] = None):
    """Leases still held whose deadline has passed, locked for a reclaim.

    ``SKIP LOCKED`` for the same reason the stalled-run sweep takes it: two beat
    workers overlapping would otherwise both reclaim the same lease and write the
    release twice. Here the second write is not merely redundant -- a reclaim is
    what authorises disposal, so a double reclaim can authorise disposing of a
    directory a second lease has already been granted on.
    """
    return (
        select(LLCWorkspaceLease)
        .where(
            LLCWorkspaceLease.released_at.is_(None),
            LLCWorkspaceLease.expires_at <= _now(now),
        )
        .with_for_update(skip_locked=True)
    )


def is_session_owner(owner: str) -> bool:
    """Whether *owner* names a chat or user-terminal session rather than a run."""
    return owner.startswith(SESSION_OWNER_PREFIXES)


async def live_lease_count(
    session: AsyncSession,
    *,
    company_id: Optional[UUID],
    now: Optional[datetime] = None,
    session_pool: Optional[bool] = None,
) -> int:
    """How many workspace slots *company_id* holds now, or with ``None`` all companies together.

    ``session_pool`` narrows to chat leases (True) or runs (False).
    """
    query = (
        select(func.count())
        .select_from(LLCWorkspaceLease)
        .where(
            LLCWorkspaceLease.released_at.is_(None),
            LLCWorkspaceLease.expires_at > _now(now),
        )
    )
    if company_id is not None:
        query = query.where(LLCWorkspaceLease.company_id == company_id)
    if session_pool is not None:
        in_pool = or_(*(LLCWorkspaceLease.owner.like(f"{prefix}%") for prefix in SESSION_OWNER_PREFIXES))
        query = query.where(in_pool if session_pool else not_(in_pool))
    return int((await session.execute(query)).scalar_one())


async def lease_for_path(session: AsyncSession, path: str, lock: bool = False) -> Optional[LLCWorkspaceLease]:
    """The lease currently held on *path*, or None; ``lock`` takes the row lock, so a holder change cannot interleave.

    Only unreleased rows: a released lease is history, and treating history as a
    holder is what would make a path un-leasable for ever.
    """
    query = select(LLCWorkspaceLease).where(LLCWorkspaceLease.path == path, LLCWorkspaceLease.released_at.is_(None))
    result = await session.execute(query.with_for_update() if lock else query)
    return result.scalars().first()


#: Written to a chat session's lease when the session closes.
SESSION_RELEASE_REASON = "chat session closed: workspace released (#23105)"
SESSION_PURPOSE = "chat session workspace (#23105)"


def session_workspace_path(root: Path, company_id: UUID, owner: str) -> str:
    """The directory a session's workspace lease is on: ``<root>/<company>/<id derived from the owner>``.

    Session-scoped, not company-scoped: a lease is one holder per path, so two concurrent chats of one company
    sharing a directory would collide on it, and one chat's close would release the other's workspace. The name is
    derived from the owner, so it is stable across the session and never carries caller-chosen characters.
    """
    return str(root / str(company_id) / str(uuid5(company_id, owner)))


def _closed_elsewhere(held: Optional[LLCWorkspaceLease], owner: str, holder: str) -> bool:
    """Whether *holder*'s hold was ended by another worker: no lease, another owner's, released, or without it.

    Live or expired alike: an expired lease nobody has reclaimed still lists exactly the holders that did not close, so
    a closed holder must not be restored by a late heartbeat.
    """
    if held is None or held.owner != owner or held.released_at is not None:
        return True
    return holder not in (held.holders or [])


def _check_generation(held: Optional[LLCWorkspaceLease], generation: Optional[int], holder: str) -> None:
    """Refuse (``WorkspaceFenced``) a writer carrying another grant's generation than the lease now on the path."""
    if generation is not None and held is not None and held.generation != generation:
        raise WorkspaceFenced(f"{holder} holds generation {generation}, the workspace is at {held.generation}")


def _check_renewal(held: Optional[LLCWorkspaceLease], owner: str, holder: str, generation: Optional[int]) -> None:
    """A renewal's refusals, in order: another grant (``WorkspaceFenced``), then a hold closed elsewhere."""
    _check_generation(held, generation, holder)
    if _closed_elsewhere(held, owner, holder):
        raise WorkspaceHolderReleased(f"{holder} no longer holds the workspace of {owner}")


async def _check_ended_grants(
    session: AsyncSession, path: str, held: Optional[LLCWorkspaceLease], generation: Optional[int], holder: str
) -> None:
    """With no lease live on *path*, a grant later than *generation* that has since ended still fences the holder."""
    if generation is None or held is not None:
        return
    if await _next_generation(session, path) - 1 > generation:
        raise WorkspaceFenced(f"{holder} holds generation {generation}, the workspace was granted again since")


async def _renew_or_grant(
    session: AsyncSession, held: Optional[LLCWorkspaceLease], who: tuple, moment: datetime, renew_only: bool
) -> LLCWorkspaceLease:
    """Renew the owner's own lease in place (the generation is kept), else take a new one via ``acquire_lease``."""
    company_id, owner, path = who
    if held is not None and held.owner == owner and (held.is_live(moment) or renew_only):
        if not held.is_live(moment):  # expired -> live takes a slot again: admission applies, as for a new lease
            await _admit_to_pool(session, owner, moment)
        held.expires_at = moment + timedelta(seconds=LEASE_TTL_SECONDS)
        return held
    return await acquire_lease(
        session, company_id=company_id, path=path, owner=owner, purpose=SESSION_PURPOSE, now=moment
    )


# The session's OWN lease on its workspace (#23105): ``acquire_lease`` does the taking, so capacity and the live-path
# rule apply unchanged, and a path held live by anyone else raises ``WorkspaceLeaseHeld``. A lease this owner already
# holds is renewed, not re-taken. *holder* is recorded in the same transaction under the row lock. ``renew_only`` (a
# heartbeat or confirm) never takes a new lease: one that is gone, another owner's, or without this holder raises
# ``WorkspaceHolderReleased``; one merely expired unreclaimed, holder still on it, is renewed in place. With
# *generation* (``lease.generation`` as granted) a renewal at another generation raises ``WorkspaceFenced``,
# whatever the owner (#23221). Renewal, same-owner revival and a joining holder keep the generation; only
# ``acquire_lease`` bumps it.
async def acquire_session_workspace(
    session: AsyncSession,
    *,
    company_id: UUID,
    owner: str,
    root: Path,
    holder: str,
    now: Optional[datetime] = None,
    renew_only: bool = False,
    generation: Optional[int] = None,
) -> LLCWorkspaceLease:
    """The session's own lease on its workspace directory, taken once and renewed while used (#23105, #23221)."""
    path = session_workspace_path(root, company_id, owner)
    await lock_workspace_path(session, path)
    held = await lease_for_path(session, path, lock=True)
    moment = _now(now)
    if renew_only:
        await _check_ended_grants(session, path, held, generation, holder)
        _check_renewal(held, owner, holder, generation)
    lease = await _renew_or_grant(session, held, (company_id, owner, path), moment, renew_only)
    if holder not in (lease.holders or []):
        lease.holders = [*(lease.holders or []), holder]
    return lease


async def release_holder(
    session: AsyncSession,
    owner: str,
    holder: str,
    reason: str,
    now: Optional[datetime] = None,
    *,
    company_id: UUID,
) -> list[LLCWorkspaceLease]:
    """*holder* has let go of *owner*'s workspace; the lease is released only when no holder, on any worker, is left.

    Under the row lock, so two closes cannot each see the other still holding it and both keep the lease. Only
    that company's lease of the owner is touched (one owner can hold one per company, #23133).
    """
    held = (LLCWorkspaceLease.owner == owner, LLCWorkspaceLease.company_id == company_id)
    query = select(LLCWorkspaceLease).where(*held, LLCWorkspaceLease.released_at.is_(None))
    result = await session.execute(query.with_for_update())
    released = []
    for lease in result.scalars().all():
        lease.holders = [h for h in (lease.holders or []) if h != holder]
        if not lease.holders:
            released.append(release_lease(lease, reason, now=now))
    return released


#: Advisory-lock keys, one per pool: admission to a pool is count-then-insert, so concurrent admissions are serialised.
_POOL_LOCK_KEYS = {False: 2310501, True: 2310502}
#: Advisory-lock namespace for the per-path first-acquisition lock (the two-key form, so it never meets a pool key).
_PATH_LOCK_NAMESPACE = 2310503


async def _serialise_pool_admission(session: AsyncSession, session_pool: bool) -> None:
    """Hold the pool's transaction-scoped lock until commit, so a second admission counts the first one's slot.

    Without it, two admissions under Read Committed both count 49 of 50 and both insert. PostgreSQL only: other
    dialects (the single-writer test databases) have no advisory locks and no concurrent writers.
    """
    get_bind = getattr(session, "get_bind", None)
    if get_bind is None or get_bind().dialect.name != "postgresql":
        return
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _POOL_LOCK_KEYS[session_pool]})


async def lock_workspace_path(session: AsyncSession, path: str) -> None:
    """Hold the path's transaction-scoped lock until commit, so a first acquisition is never concurrent with another.

    A path with no lease has no row to lock: two workers opening the same chat would both find none, and the second
    would then refuse the first's fresh same-owner lease (``WorkspaceLeaseHeld``) or its slot. Queued on this lock, the
    second looks up after the first commits and joins the lease under the row lock. PostgreSQL only, as above.
    """
    get_bind = getattr(session, "get_bind", None)
    if get_bind is None or get_bind().dialect.name != "postgresql":
        return
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:ns, hashtext(:path))"), {"ns": _PATH_LOCK_NAMESPACE, "path": path}
    )


async def _admit_to_pool(session: AsyncSession, owner: str, moment: datetime) -> None:
    """Take the owner's pool lock, count its live leases, and refuse (``WorkspaceCapacityExhausted``) at the cap."""
    in_session_pool = is_session_owner(owner)
    cap = CHAT_WORKSPACE_CAP if in_session_pool else WORKSPACE_CAP
    await _serialise_pool_admission(session, in_session_pool)
    if await live_lease_count(session, company_id=None, now=moment, session_pool=in_session_pool) >= cap:
        raise WorkspaceCapacityExhausted(
            f"all {cap} workspace slots are held by live leases; none has expired, so none can be reclaimed"
        )


async def _next_generation(session: AsyncSession, path: str) -> int:
    """The generation of the next grant on *path*: its highest so far, released rows included, plus one (#23221)."""
    highest = await session.execute(
        select(func.coalesce(func.max(LLCWorkspaceLease.generation), 0)).where(LLCWorkspaceLease.path == path)
    )
    return int(highest.scalar() or 0) + 1


async def _take_slot(session: AsyncSession, path: str, owner: str, moment: datetime) -> None:
    """Under the path lock: reclaim what expired, refuse a live holder of *path*, then admit *owner* to its pool.

    Reclaiming before counting is what makes the ceiling self-clearing: the situation that blocked the
    release-pipeline fix (every slot held by leases whose holders were gone) resolves on the next acquire.
    """
    await reclaim_expired(session, now=moment)
    held = await lease_for_path(session, path)
    if held is not None and held.is_live(moment):
        raise WorkspaceLeaseHeld(f"{path} is leased to {held.owner!r} until {held.expires_at.isoformat()}")
    await _admit_to_pool(session, owner, moment)


async def _persist_grant(session: AsyncSession, lease: LLCWorkspaceLease) -> LLCWorkspaceLease:
    """Insert the new grant row and log it."""
    session.add(lease)
    await session.flush()
    logger.info(
        "#16818: workspace %s leased to %s for %s until %s (generation %d)",
        lease.path,
        lease.owner,
        lease.purpose,
        lease.expires_at,
        lease.generation,
    )
    return lease


# The path's advisory lock is taken first (#23221): the live check and the insert are one decision, and a disposal
# sweep holds the same lock across its own check and delete, so neither interleaves with the other. The new row's
# ``generation`` is the path's highest plus one, computed under that lock.
async def acquire_lease(
    session: AsyncSession,
    *,
    company_id: UUID,
    path: str,
    owner: str,
    purpose: str,
    heartbeat_run_id: Optional[UUID] = None,
    branch: Optional[str] = None,
    ttl_seconds: Optional[int] = None,
    now: Optional[datetime] = None,
) -> LLCWorkspaceLease:
    """Take a lease on *path* for *owner*, reclaiming anything expired first (#16818, #23221)."""
    moment = _now(now)
    await lock_workspace_path(session, path)
    await _take_slot(session, path, owner, moment)
    lease = LLCWorkspaceLease(
        company_id=company_id,
        path=path,
        owner=owner,
        purpose=purpose,
        heartbeat_run_id=heartbeat_run_id,
        branch=branch,
        acquired_at=moment,
        expires_at=moment + timedelta(seconds=ttl_seconds or LEASE_TTL_SECONDS),
        generation=await _next_generation(session, path),
    )
    return await _persist_grant(session, lease)


def release_lease(lease: LLCWorkspaceLease, reason: str, now: Optional[datetime] = None) -> LLCWorkspaceLease:
    """Hand *lease* back, recording why.

    Idempotent: a lease already released keeps its original reason and timestamp. A
    second release would otherwise rewrite a clean handback as a reclaim purely
    because a sweep ran afterwards, and the audit trail would then describe a
    recovery that never happened.
    """
    if lease.released_at is not None:
        return lease
    lease.released_at = _now(now)
    lease.release_reason = reason
    return lease


async def release_for_run(
    session: AsyncSession, heartbeat_run_id: UUID, reason: str, now: Optional[datetime] = None
) -> list[LLCWorkspaceLease]:
    """Release every lease a run holds. The sweep's half of #16817's AC2."""
    result = await session.execute(
        select(LLCWorkspaceLease).where(
            LLCWorkspaceLease.heartbeat_run_id == heartbeat_run_id,
            LLCWorkspaceLease.released_at.is_(None),
        )
    )
    leases = list(result.scalars().all())
    for lease in leases:
        release_lease(lease, reason, now=now)
    if leases:
        logger.info("#16818: released %d workspace lease(s) held by run %s", len(leases), heartbeat_run_id)
    return leases


async def reclaim_expired(session: AsyncSession, now: Optional[datetime] = None) -> Sequence[LLCWorkspaceLease]:
    """Reclaim every lease past its deadline, returning what was taken back.

    The returned leases are the disposal candidates -- reclaimed, so their slot is
    free, but their directory untouched until ``workspace_disposal`` establishes the
    work reached the remote.
    """
    result = await session.execute(expired_lease_select(now))
    reclaimed = []
    for lease in result.scalars().all():
        # The WHERE clause already excludes live leases. This repeats it in Python on
        # purpose: reclaiming a live lease hands a working agent's directory to someone
        # else, and the only thing standing between that and a mistyped filter is one
        # clause in one query. A second check costs nothing per sweep and makes the
        # property assertable without a database.
        if lease.is_live(_now(now)):
            logger.error("#16818: refusing to reclaim live lease on %s held by %s", lease.path, lease.owner)
            continue
        reclaimed.append(lease)
        release_lease(lease, RECLAIM_REASON, now=now)
        logger.warning(
            "#16818: reclaimed workspace %s from %s (expired %s, purpose %r)",
            lease.path,
            lease.owner,
            lease.expires_at,
            lease.purpose,
        )
    return reclaimed


__all__ = [
    "LEASE_TTL_SECONDS",
    "RECLAIM_REASON",
    "WORKSPACE_CAP",
    "WorkspaceCapacityExhausted",
    "WorkspaceFenced",
    "WorkspaceHolderReleased",
    "WorkspaceLeaseHeld",
    "acquire_lease",
    "CHAT_WORKSPACE_CAP",
    "SESSION_OWNER_PREFIXES",
    "SESSION_PURPOSE",
    "is_session_owner",
    "SESSION_RELEASE_REASON",
    "acquire_session_workspace",
    "release_holder",
    "session_workspace_path",
    "expired_lease_select",
    "lease_for_path",
    "lock_workspace_path",
    "live_lease_count",
    "live_lease_select",
    "reclaim_expired",
    "release_lease",
    "release_for_run",
]
