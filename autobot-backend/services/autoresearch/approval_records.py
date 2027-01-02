# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the ``/autoresearch/approvals`` addresses read from the ``approvals`` table (#13421).

The routes are in ``api/autoresearch_approvals.py``.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List

from sqlalchemy.ext.asyncio import AsyncSession

from models.approval import Approval, ApprovalStatus
from services.approval_gate_service import ApprovalGateService
from services.approval_lifecycle import approval_unexpired_clause

from .approval_gate import SOURCE

#: Rows read at once. A row is pending only as long as its run waits, so few ever are.
_PAGE_LIMIT = 200


async def _pending_rows(db: AsyncSession) -> List[Approval]:
    """Pending autoresearch rows; the calling routes admit administrators only."""
    return await ApprovalGateService(db).list_pending(
        viewer=None, is_admin=True, source=SOURCE, limit=_PAGE_LIMIT, offset=0
    )


def _request_shape(row: Approval) -> Dict[str, Any]:
    context = row.context or {}
    return {
        "session_id": context.get("session_id"),
        "experiment_id": context.get("experiment_id"),
        "details": context.get("details", {}),
        "requested_at": context.get("requested_at"),
        "status": "pending",
    }


async def pending_requests(db: AsyncSession) -> List[Dict[str, Any]]:
    """The pending requests in the list route's shape."""
    return [_request_shape(row) for row in await _pending_rows(db)]


async def find_pending(db: AsyncSession, session_id: str, experiment_id: str) -> uuid.UUID | None:
    """The id of this experiment's newest pending row, or ``None``. Found by query, whatever the list holds."""
    rows = await ApprovalGateService(db).list_approvals(
        status=ApprovalStatus.PENDING.value,
        source=SOURCE,
        limit=1,
        extra_where=(
            approval_unexpired_clause(),
            Approval.context["session_id"].astext == session_id,
            Approval.context["experiment_id"].astext == experiment_id,
        ),
    )
    return rows[0].id if rows else None
