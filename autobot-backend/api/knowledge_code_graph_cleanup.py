# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Legacy unscoped code-graph rows: report them, and PROPOSE their removal (#21010).

Endpoints (mounted under ``/knowledge/chroma``, admin only):
    GET  /knowledge/chroma/code-graph-unscoped                   read-only count
    POST /knowledge/chroma/code-graph-unscoped/cleanup-requests  PROPOSE deleting them

The POST creates a PENDING approval and deletes nothing; the deletion runs only from the post-approval
handler after a human approves (#17038). Until then every graph reader already excludes these rows.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_knowledge_chroma import UnscopedCodeGraphCleanupResponse, UnscopedCodeGraphResponse
from api.user_management.dependencies import get_db_session
from auth_middleware import check_admin_permission, get_current_user
from models.approval import Approval
from services.approval_gate_service import ApprovalGateService
from services.code_graph_unscoped_cleanup import ACTION as UNSCOPED_DELETE
from services.code_graph_unscoped_cleanup import collection_name, register_unscoped_delete, scan_unscoped_records
from services.kb_cleanup_proposals import cleanup_proposal, create_proposal_once, record_cleanup_proposed

router = APIRouter(prefix="/code-graph-unscoped", dependencies=[Depends(check_admin_permission)])

# Registered at this router's import time so the handler exists before any approve() can reach it.
register_unscoped_delete()


@router.get("", response_model=UnscopedCodeGraphResponse)
async def count_unscoped_code_graph_rows() -> UnscopedCodeGraphResponse:
    """How many legacy rows carry no code source (read-only); ``available`` False means the graph was unreadable."""
    report = await scan_unscoped_records()
    return UnscopedCodeGraphResponse(available=report.available, unscoped=len(report.ids))


async def _create_proposal(
    service: ApprovalGateService, current_user: dict, count: int, approval_id: uuid.UUID
) -> Approval:
    """Audit-log, then create, the pending proposal (the audit row names the approval it precedes)."""
    collection = collection_name()
    await record_cleanup_proposed(
        approval_id,
        current_user,
        operation="code_graph.unscoped_delete_proposed",
        resource=f"chroma:{collection}",
    )
    return await service.create_approval(
        **cleanup_proposal(
            current_user,
            title=f"Delete {count} unscoped code-graph rows",
            description=(
                "These code-graph rows were written before the graph was scoped to a code source. "
                "No reader returns them. Approving deletes the rows that are still unscoped when it runs."
            ),
            context={"action": UNSCOPED_DELETE, "collection": collection, "unscoped_at_proposal": count},
            approval_id=approval_id,
        )
    )


@router.post("/cleanup-requests", response_model=UnscopedCodeGraphCleanupResponse, status_code=status.HTTP_201_CREATED)
async def propose_unscoped_code_graph_cleanup(
    current_user: dict = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> UnscopedCodeGraphCleanupResponse:
    """Propose deleting the legacy unscoped rows -- a request, not a deletion.

    Refused when the graph is unreadable or holds no unscoped row, so a reviewer is never asked to decide on
    something that could not execute. The handler re-reads the rows when the proposal is approved.
    """
    report = await scan_unscoped_records()
    if not report.available:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The code graph could not be read")
    if not report.ids:
        raise HTTPException(status.HTTP_409_CONFLICT, "The code graph holds no unscoped rows")
    service = ApprovalGateService(session)
    collection = collection_name()
    approval = await create_proposal_once(
        service,
        UNSCOPED_DELETE,
        "collection",
        collection,
        lambda approval_id: _create_proposal(service, current_user, len(report.ids), approval_id),
        current_user=current_user,
        resource=f"chroma:{collection}",
    )
    return UnscopedCodeGraphCleanupResponse(
        approval_id=str(approval.id), status=approval.status, action=UNSCOPED_DELETE, unscoped=len(report.ids)
    )
