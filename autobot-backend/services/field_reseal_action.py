# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Re-seals field-sealed credentials under the new root key, only behind an approved request (#20744).

After ``AUTOBOT_SECRETS_ROOT_KEY`` is rotated, every ``fe1.`` value fails to open. The proposal
(``api/admin_field_reseal.py``) is an ordinary approval-gate request; approving it runs
:func:`execute_field_reseal`, which opens each registered value under ``AUTOBOT_SECRETS_ROOT_KEY_PREVIOUS``
and seals it under the current key. Idempotent: a value that already opens under the current key is skipped.
A value that opens under neither key, or that changed while it was being re-sealed, keeps its stored bytes
and is named in the outcome. The outcome records site names and counts, never a value (#17038).
"""

from __future__ import annotations

import asyncio
import binascii
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from autobot_shared.field_encryption import FieldDecryptionError, reseal_field, reseal_tagged, storage_context
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.secrets_envelope import load_previous_root_key
from services.approval_execution import note_not_done, register_post_approval_action
from services.field_reseal_sites import FIELD_SITES, FieldSite, redis_sites
from services.kb_cleanup_proposals import record_cleanup_outcome

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "field_seal_reseal"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.admin_field_reseal"
RESOURCE = "field-sealed credentials"
PM_SITE = "company_pm_config"

# Compare-and-set: the write lands only if the value is still the one that was read, so a save made
# by the product while this runs is never overwritten with a re-sealed copy of the older value.
_CAS_SCRIPT = "if redis.call('GET', KEYS[1]) == ARGV[1] then redis.call('SET', KEYS[1], ARGV[2]) return 1 end return 0"


#: What one corrupt or unreadable value can raise: it becomes one named failure, never an aborted batch.
_RESET_FAILED = f"{PM_SITE} (transaction reset failed)"
_UNREADABLE = (FieldDecryptionError, RuntimeError, binascii.Error, ValueError)


@dataclass
class SiteOutcome:
    """What happened to one site's values. ``failed`` holds names and ids, never values."""

    name: str
    resealed: int = 0
    unchanged: int = 0
    failed: list[str] = field(default_factory=list)

    def describe(self) -> str:
        text = f"{self.name}: {self.resealed} re-sealed, {self.unchanged} unchanged"
        return f"{text}, FAILED {', '.join(self.failed)}" if self.failed else text


async def _reseal_redis_site(redis: Any, site: FieldSite, previous: bytes) -> SiteOutcome:
    out = SiteOutcome(site.name)
    raw = await redis.get(site.location)
    if not raw:
        out.unchanged = 1
        return out
    stored = decode_redis_value(raw)
    try:
        fresh = reseal_tagged(stored, context=storage_context("redis", site.location), previous_root_key=previous)
    except _UNREADABLE as exc:
        logger.error("Re-seal of %s failed: %s", site.name, type(exc).__name__)
        out.failed.append(site.name)
        return out
    if fresh is None:
        out.unchanged = 1
    elif await redis.eval(_CAS_SCRIPT, 1, site.location, stored, fresh):
        out.resealed = 1
    else:
        out.failed.append(f"{site.name} (changed while re-sealing)")
    return out


async def _reseal_redis_site_isolated(redis: Any, site: FieldSite, previous: bytes) -> SiteOutcome:
    """One site's Redis error is that site's failure, never the batch's: the others still re-seal and are counted."""
    try:
        return await _reseal_redis_site(redis, site, previous)
    except Exception as exc:  # noqa: BLE001 -- any Redis/transport error; CancelledError still propagates
        logger.error("Re-seal of %s failed: %s", site.name, type(exc).__name__)
        return SiteOutcome(site.name, failed=[f"{site.name} (Redis error)"])


async def _reseal_pm_row(session: "AsyncSession", row: Any, previous: bytes, out: SiteOutcome) -> None:
    from sqlalchemy import update

    from llc.sync.outbound_sync import pm_config_context
    from user_management.models.organization import Organization

    try:
        fresh = reseal_field(row.external_pm_config, context=pm_config_context(row.id), previous_root_key=previous)
    except _UNREADABLE as exc:
        logger.error("Re-seal of a company PM config failed: %s", type(exc).__name__)
        out.failed.append(f"organization {row.id}")
        return
    if fresh is None:
        out.unchanged += 1
        return
    moved = await session.execute(
        update(Organization)
        .where(Organization.id == row.id, Organization.external_pm_config == row.external_pm_config)
        .values(external_pm_config=fresh)
    )
    if moved.rowcount:
        out.resealed += 1
    else:
        out.failed.append(f"organization {row.id} (changed while re-sealing)")


async def _reseal_pm_configs(session: "AsyncSession", previous: bytes) -> SiteOutcome:
    from sqlalchemy import select

    from user_management.models.organization import Organization

    out = SiteOutcome(PM_SITE)
    rows = await session.execute(
        select(Organization.id, Organization.external_pm_config).where(Organization.external_pm_config.isnot(None))
    )
    for row in rows.all():
        await _reseal_pm_row(session, row, previous, out)
    return out


async def _reset_after_lost_connection(approval: "Approval", session: "AsyncSession") -> None:
    """Roll the outer transaction back and reload the approval: a savepoint rollback cannot repair it.

    After a lost connection the next commit would raise ``PendingRollbackError``, so the outcome record (and the
    dispatcher's failure record on this same session) would never be written. Nothing is lost by the rollback:
    the PM site's writes were already undone, and the Redis sites have not been touched yet.
    """
    await session.rollback()
    await session.refresh(approval)  # a rollback expires the loaded approval; the outcome record reads it


async def _clear_failed_transaction(session: "AsyncSession") -> None:
    """A reload that lost the connection leaves the transaction unusable again: roll it back once more."""
    try:
        await session.rollback()
    except Exception as exc:  # noqa: BLE001 -- the outcome commit below then fails visibly if it is still unusable
        logger.error("Second rollback after a failed reload also failed: %s", type(exc).__name__)


async def _reset_failure(approval: "Approval", session: "AsyncSession") -> list[str]:
    """Reset the transaction; a reset that fails (database still down) is named as a site failure, never swallowed.

    The Redis sites still run, and the outcome record that follows fails visibly if the database is still gone.
    """
    try:
        await _reset_after_lost_connection(approval, session)
    except Exception as exc:  # noqa: BLE001 -- any database error; CancelledError still propagates
        logger.error("Reset of the transaction after a lost connection failed: %s", type(exc).__name__)
        await _clear_failed_transaction(session)  # the failed reload may have invalidated the new transaction too
        return [_RESET_FAILED]
    return []


async def _reseal_pm_isolated(approval: "Approval", session: "AsyncSession", previous: bytes) -> SiteOutcome:
    """A database error on the PM site is that site's failure, never the batch's, like the Redis sites (#22994).

    The savepoint undoes the site's partial writes and keeps the transaction usable for the sites and the outcome
    record that follow, so the site is reported as failed with nothing re-sealed in it. A database error that
    invalidated the connection is the exception: the transaction is then unusable, so it is reset first.
    """
    try:
        async with session.begin_nested():
            return await _reseal_pm_configs(session, previous)
    except Exception as exc:  # noqa: BLE001 -- any database error; CancelledError still propagates
        logger.error("Re-seal of %s failed: %s", PM_SITE, type(exc).__name__)
        failed = [f"{PM_SITE} (database error)"]
        if getattr(exc, "connection_invalidated", False):  # SQLAlchemy DBAPIError: the connection is gone
            failed += await _reset_failure(approval, session)
        return SiteOutcome(PM_SITE, failed=failed)


async def _reseal_all(approval: "Approval", session: "AsyncSession", previous: bytes) -> list[SiteOutcome]:
    outcomes = [await _reseal_pm_isolated(approval, session, previous)]
    redis = await get_async_redis_client()
    for site in redis_sites():
        if redis is None:
            outcomes.append(SiteOutcome(site.name, failed=[f"{site.name} (Redis unavailable)"]))
        else:
            outcomes.append(await _reseal_redis_site_isolated(redis, site, previous))
    return outcomes


def _not_here() -> list[str]:
    return [f"{site.name}: not re-sealed here ({site.reseal_note})" for site in FIELD_SITES if not site.resealable]


@dataclass(frozen=True)
class _RecordedApproval:
    """The approval fields the outcome recorder reads, captured before any reset can expire the ORM object.

    record_cleanup_outcome is annotated with the ORM Approval but reads only these two fields, so _record takes Any.
    """

    id: uuid.UUID
    decided_by_user: str | None


async def execute_field_reseal(approval: "Approval", session: "AsyncSession") -> None:
    """Re-seal every registered value the approved gate named, and record what happened.

    The outcome is recorded from a plain snapshot of the approval, taken before any reset: a rollback expires the
    ORM object, and if reloading it then fails the record must still be written (#17038 paper trail).
    """
    record_as = _RecordedApproval(id=approval.id, decided_by_user=approval.decided_by_user)
    try:
        previous = load_previous_root_key()
    except RuntimeError:
        note_not_done(approval)
        await _record(record_as, session, False, "AUTOBOT_SECRETS_ROOT_KEY_PREVIOUS is not usable; nothing was changed")
        return
    outcomes = await _reseal_all(approval, session, previous)
    lines = [o.describe() for o in outcomes] + _not_here()
    reset_failed = any(_RESET_FAILED in o.failed for o in outcomes)
    done = not any(o.failed for o in outcomes)
    if not done:
        note_not_done(approval)  # the real approval: the recorder gets a snapshot and flags nothing
    await _record_then_reload(record_as, approval, session, done, "; ".join(lines), reset_failed)


async def _record_then_reload(
    record_as: _RecordedApproval, approval: "Approval", session: "AsyncSession", done: bool, reason: str, reload: bool
) -> None:
    """Record the outcome; after a failed reset, reload the approval the dispatcher reads next.

    A record that commits proves the database is back, so the reload runs plainly. A record that raises is re-raised
    unchanged; the reload is still attempted so the dispatcher's own error path can read the approval, but its
    failure is only logged, never allowed to mask the record's error.
    """
    try:
        await _record(record_as, session, done, reason)
    except (Exception, asyncio.CancelledError):  # not SystemExit / KeyboardInterrupt: no database IO on those
        if reload:
            await _reload_after_failed_record(approval, session)
        raise
    if reload:
        await session.refresh(approval)


async def _reload_after_failed_record(approval: "Approval", session: "AsyncSession") -> None:
    try:
        await session.rollback()
        await session.refresh(approval)
    except Exception as exc:  # noqa: BLE001 -- the record's own error is re-raised by the caller; this must not mask it
        logger.error("Reload of the approval after a failed outcome record also failed: %s", type(exc).__name__)


async def _record(approval: Any, session: "AsyncSession", done: bool, reason: str) -> None:
    await record_cleanup_outcome(
        approval,
        session,
        operation="field_seal.reseal",
        done=done,
        resource=RESOURCE,
        summary="Field-seal re-key",
        reason=reason,
        mark=False,
    )


def register_field_reseal() -> None:
    """Idempotent. Server-only and admin-decided: this approves rewriting stored credential data."""
    register_post_approval_action(
        ACTION, execute_field_reseal, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )


__all__ = ["ACTION", "PROPOSED_BY", "execute_field_reseal", "register_field_reseal"]
