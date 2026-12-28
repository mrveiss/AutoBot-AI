# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Admin API: propose purging the log lines that captured env-override values (#23456, #23427, #17038).

Endpoints (admin only):
    GET  /api/admin/log-env-override-purge/scan      counts per log file -- read-only, no line text
    POST /api/admin/log-env-override-purge/requests  PROPOSE the purge: a PENDING approval, nothing rewritten

The POST creates a request and returns. It rewrites nothing and cannot approve anything: the purge runs only from
``services.log_env_override_purge_action``, after a human approves in the Approvals inbox. One proposal per backend
(it covers the rotated log files of the node it runs on; live logs are skipped and can be re-proposed after
rotation). Rotating the exposed credential is a manual human step recorded on the approval; ``*.gz`` and
``backup/`` copies are listed, not purged (#23494).
"""

import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas_log_env_override_purge import FileCount, PurgeRequestResponse, ScanResponse
from api.user_management.dependencies import get_db_session
from auth_middleware import check_admin_permission, get_current_user
from autobot_shared.logging_manager import get_logger
from models.approval import Approval
from services.approval_gate_service import ApprovalGateService
from services.kb_cleanup_proposals import cleanup_proposal, create_proposal_once, record_cleanup_proposed
from services.log_env_override_purge_action import (
    ACTION,
    PROPOSED_OPERATION,
    RESOURCE,
    ROTATION_NOTE,
    register_log_env_override_purge_action,
)
from services.log_env_override_scan import LogScanResult, scan_log_files

logger = get_logger(__name__)
router = APIRouter(prefix="/admin/log-env-override-purge", dependencies=[Depends(check_admin_permission)])

# Registered at this router's import time so the handler exists before any approve() can reach it.
register_log_env_override_purge_action()


def _scan_response(result: LogScanResult) -> ScanResponse:
    return ScanResponse(
        files=[FileCount(name=f.name, matches=f.matches) for f in result.files],
        total_matches=result.total,
        skipped=result.skipped,
        out_of_scope=result.out_of_scope,
    )


def _description(result: LogScanResult) -> str:
    live = [n.split(":")[0] for n in result.skipped if n.endswith("live log, purge after rotation")]
    return (
        f"Before #23427 the config loader logged environment-override values. {result.total} line(s) in "
        f"{len(result.files)} ROTATED log file(s) of this backend match that old format. Approving drops exactly "
        "those lines (and any continuation lines of the same value); every other line is kept and each file is "
        "rewritten atomically. Live logs are never rewritten (several workers append to them): "
        f"{', '.join(live) or 'none found'} - re-propose after the next rotation. Archives (*.gz) and backup/ copies "
        f"are NOT purged here (#23494): {', '.join(result.out_of_scope) or 'none found'}. The only residual risk is "
        f"a log rotation landing in the instant before a file's swap. {ROTATION_NOTE} Rotate the exposed credential "
        "by hand and record it as a comment on this approval."
    )


async def _create(service: ApprovalGateService, user: dict, result: LogScanResult, approval_id: uuid.UUID) -> Approval:
    """Audit-log, then create, the pending proposal (the audit row names the approval it precedes)."""
    await record_cleanup_proposed(approval_id, user, operation=PROPOSED_OPERATION, resource=RESOURCE)
    context = {
        "action": ACTION,
        "files": [{"name": f.name, "matches": f.matches} for f in result.files],
        "total_matches": result.total,
        "out_of_scope": result.out_of_scope,
        "rotation": "manual",
    }
    return await service.create_approval(
        **cleanup_proposal(
            user,
            title="Purge log lines that captured environment-override values",
            description=_description(result),
            context=context,
            approval_id=approval_id,
        )
    )


@router.get("/scan", response_model=ScanResponse)
async def scan_logs() -> ScanResponse:
    """Count the matching lines per log file (no line text is returned or logged)."""
    return _scan_response(await asyncio.to_thread(scan_log_files))


@router.post("/requests", response_model=PurgeRequestResponse, status_code=status.HTTP_201_CREATED)
async def propose_log_purge(
    current_user: dict = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)
) -> PurgeRequestResponse:
    """Propose the purge: a request, not a rewrite. 409 when no rotated file holds a matching line."""
    result = await asyncio.to_thread(scan_log_files)
    if not result.files:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "No rotated log file holds a line in the old override format; a live log can be re-proposed after rotation",
        )
    service = ApprovalGateService(session)
    approval = await create_proposal_once(
        service,
        ACTION,
        "rotation",
        "manual",
        lambda approval_id: _create(service, current_user, result, approval_id),
        current_user=current_user,
        resource=RESOURCE,
    )
    return PurgeRequestResponse(approval_id=str(approval.id), status=approval.status, action=ACTION)
