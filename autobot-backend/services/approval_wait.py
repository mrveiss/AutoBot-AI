# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Wait for the decision on one approval row (#13421).

For a run whose state lives in one process's memory: a decision may reach any process, so the
holder reads its own row instead of registering a resume handler. The row is the only decision.
If the holder dies, the row still carries ``expires_at``: a late decision is refused and the
expiry sweep marks it. A read that fails is logged and tried again until the deadline, and a
cancelled wait withdraws its row. Each database call is given the time left, and never less than
``_MIN_CALL_SECONDS``, so a stalled one cannot hold the wait open.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import TimingConstants
from autobot_shared.time_utils import now_utc
from models.approval import ApprovalStatus
from services.approval_gate_service import ApprovalGateService
from user_management.database import get_async_session_factory

logger = get_logger(__name__)

#: The least a database call is given, so a decision committed just before the deadline is still read.
_MIN_CALL_SECONDS: float = TimingConstants.MEDIUM_DELAY


async def _status_of(approval_id: uuid.UUID) -> str:
    """The row's status, read in a new session so another process's decision is seen."""
    async with get_async_session_factory()() as db:
        approval = await ApprovalGateService(db).get(approval_id)
    return "missing" if approval is None else approval.status


def _call_limit(deadline: datetime) -> float:
    return max((deadline - now_utc()).total_seconds(), _MIN_CALL_SECONDS)


async def _read(approval_id: uuid.UUID, deadline: datetime) -> str:
    """:func:`_status_of`, answering ``pending`` (never a yes) when the read fails or stalls."""
    try:
        return await asyncio.wait_for(_status_of(approval_id), timeout=_call_limit(deadline))
    except Exception:
        logger.warning("Could not read approval %s", approval_id, exc_info=True)
        return ApprovalStatus.PENDING.value


async def _expire_row(approval_id: uuid.UUID) -> None:
    async with get_async_session_factory()() as db:
        await ApprovalGateService(db).expire_if_pending(approval_id)


async def _expire(approval_id: uuid.UUID, deadline: datetime) -> str:
    """Expire this one row through the service, then read what it ended as."""
    try:
        await asyncio.wait_for(_expire_row(approval_id), timeout=_call_limit(deadline))
    except Exception:
        logger.warning("Could not expire approval %s; the expiry sweep will", approval_id, exc_info=True)
    return await _read(approval_id, deadline)


async def _withdraw_row(approval_id: uuid.UUID) -> None:
    async with get_async_session_factory()() as db:
        await ApprovalGateService(db).withdraw(approval_id)


async def _withdraw(approval_id: uuid.UUID) -> None:
    try:
        await asyncio.wait_for(_withdraw_row(approval_id), timeout=_MIN_CALL_SECONDS)
    except Exception:
        logger.warning("Could not withdraw approval %s; it expires at its deadline", approval_id, exc_info=True)


async def wait_for_decision(approval_id: uuid.UUID, deadline: datetime, poll: float) -> str:
    """Poll the row until it leaves ``pending`` or *deadline* (its ``expires_at``) passes.

    Returns the row's status. At the deadline the row is expired through the service first, so the
    answer is ``expired``, or the decision that was committed just before it; ``pending`` when the
    row cannot be read. Only ``approved`` may be treated as a yes.
    """
    pending = ApprovalStatus.PENDING.value
    try:
        while (status := await _read(approval_id, deadline)) == pending:
            left = (deadline - now_utc()).total_seconds()
            if left <= 0:
                return await _expire(approval_id, deadline)
            await asyncio.sleep(min(poll, left))
        return status
    except asyncio.CancelledError:
        await asyncio.shield(_withdraw(approval_id))
        raise
