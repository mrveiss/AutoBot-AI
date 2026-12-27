# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Puts the database guard on ``audit_logs`` into effect (#22004).

The triggers come with a migration and refuse nothing until ``audit_chain_anchors`` holds a ``guard`` row
(``autobot_shared/audit_chain_guard.py``). ``ensure_on`` writes that row after a clean verification of the
whole chain, so a table that is already damaged is reported before it is frozen as it is. Nothing here takes
the guard off again. Whoever uses the role that owns the tables, or a superuser, can: by dropping or disabling
a trigger, or by replacing its function. PostgreSQL keeps no record of that, so every full verification through
``chain_watch`` (the daily task, the admin route), clean or not, looks for the triggers, and records an
``audit.guard_missing`` event naming the ones that are missing or disabled although the guard was put into
effect. A replaced function is not noticed.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select, text

from autobot_shared import audit_chain
from autobot_shared.audit_chain_guard import TRIGGERS
from autobot_shared.audit_chain_writer import chain_key
from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.models.audit_chain_anchor import GUARD_KIND, AuditChainAnchor
from services.audit import audit
from services.audit.integrity import IntegrityReport
from services.audit.taxonomy import AuditAction
from user_management.database import db_session_context

logger = get_logger(__name__)

ACTOR = "system:audit_chain"

# ``tgenabled``: D is disabled, R fires only on a replica.
_ACTIVE_TRIGGERS = text(
    "SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
    "JOIN pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = 'public' AND NOT t.tgisinternal AND t.tgenabled IN ('O', 'A')"
)


async def _missing_triggers(session: Any) -> list[str]:
    active = {(table, trigger) for table, trigger in await session.execute(_ACTIVE_TRIGGERS)}
    return [trigger for table, trigger in TRIGGERS if (table, trigger) not in active]


async def _is_on(session: Any) -> bool:
    stmt = select(AuditChainAnchor.seq).where(AuditChainAnchor.kind == GUARD_KIND).limit(1)
    return (await session.execute(stmt)).first() is not None


def _guard_anchor(report: IntegrityReport) -> AuditChainAnchor:
    """The row that switches the guard on, sealed like the genesis: it names the last row that was verified."""
    key, kid = chain_key()
    return AuditChainAnchor(
        kind=GUARD_KIND,
        seq=report.head_seq,
        hash=report.head_hash,
        mac=audit_chain.row_mac(key, report.head_hash or ""),
        key_id=kid,
        pre_chain_count=report.pre_chain_count,
    )


def _missing_event(missing: list[str]) -> audit.AuditEvent:
    return audit.AuditEvent(
        category=audit.AuditCategory.SECURITY,
        action=AuditAction.AUDIT_GUARD_MISSING.value,
        actor_id=ACTOR,
        resource_type="audit_log",
        outcome="failure",
        metadata={"missing_or_disabled": missing},
    )


async def _switch_on(report: IntegrityReport) -> tuple[bool, list[str]]:
    """Record the guard unless it is recorded or a trigger is missing; ``(was on already, missing triggers)``."""
    async with db_session_context() as session:
        if session.get_bind().dialect.name != "postgresql":
            return False, []
        missing, was_on = await _missing_triggers(session), await _is_on(session)
        switching = not (missing or was_on)
        if switching:
            session.add(_guard_anchor(report))
    if switching:
        logger.warning("Audit log guard is on from row %d: the database now refuses changes", report.head_seq)
    return was_on, missing


async def _report_missing(was_on: bool, missing: list[str]) -> None:
    if not missing:
        return
    logger.error("Audit log guard: not enforced, trigger(s) missing or disabled: %s", ", ".join(missing))
    if was_on:
        await audit.record(_missing_event(missing))


async def check() -> None:
    """After a full verification that does not switch the guard on: report a lifted trigger, or that it is off."""
    try:
        async with db_session_context() as session:
            if session.get_bind().dialect.name != "postgresql":
                return
            was_on, missing = await _is_on(session), await _missing_triggers(session)
        await _report_missing(was_on, missing)
    except Exception as exc:  # noqa: BLE001 -- the verification has its own result; this only adds to it
        logger.error("Audit log guard: could not be checked: %s", type(exc).__name__)
        return
    if not was_on:
        logger.warning("Audit log guard: not on; it takes a clean check of the whole chain whose tail matched")


async def ensure_on(report: IntegrityReport) -> None:
    """Switch the guard on after *report*, a clean run over the whole chain whose tail matched.

    Every such run also checks the triggers: one that is missing or disabled is logged, and recorded when the
    guard was on. A failure in here does not fail the verification that called it; the next full run tries again.
    """
    if not (report.ok and report.head_seq):
        await check()  # nothing to switch it on from, for example no row yet: a lifted trigger is still reported
        return
    try:
        was_on, missing = await _switch_on(report)
        await _report_missing(was_on, missing)
    except Exception as exc:  # noqa: BLE001 -- the verification itself succeeded and must be reported as such
        logger.error("Audit log guard: could not be checked or switched on: %s", type(exc).__name__)
