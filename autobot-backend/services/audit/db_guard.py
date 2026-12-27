# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Puts the database guard on ``audit_logs`` into effect (#22004).

The triggers come with a migration and refuse nothing until ``audit_chain_anchors`` holds a ``guard`` row
(``autobot_shared/audit_chain_guard.py``). ``ensure_on`` writes that row after a clean verification of the
whole chain, so a table that is already damaged is reported before it is frozen as it is. Nothing here takes
the guard off again: only the role that owns the tables can, by dropping the triggers.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select, text

from autobot_shared import audit_chain
from autobot_shared.audit_chain_guard import TRIGGERS
from autobot_shared.audit_chain_writer import chain_key
from autobot_shared.logging_manager import get_logger
from autobot_shared.user_management.models.audit_chain_anchor import GUARD_KIND, AuditChainAnchor
from services.audit.integrity import IntegrityReport
from user_management.database import db_session_context

logger = get_logger(__name__)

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


async def _switch_on(report: IntegrityReport) -> None:
    async with db_session_context() as session:
        if session.get_bind().dialect.name != "postgresql":
            return
        missing = await _missing_triggers(session)
        if missing:
            logger.error("Audit log guard: not enforced, trigger(s) missing or disabled: %s", ", ".join(missing))
            return
        if await _is_on(session):
            return
        session.add(_guard_anchor(report))
    logger.warning("Audit log guard is on from row %d: the database now refuses changes", report.head_seq)


async def ensure_on(report: IntegrityReport) -> None:
    """Switch the guard on after *report*, a clean run over the whole chain whose tail matched.

    Every such run also checks that the triggers are still there. A failure is logged and does not fail the
    verification that called this; the next full run tries again.
    """
    if not (report.ok and report.head_seq):
        return
    try:
        await _switch_on(report)
    except Exception as exc:  # noqa: BLE001 -- the verification itself succeeded and must be reported as such
        logger.error("Audit log guard: could not be checked or switched on: %s", type(exc).__name__)
