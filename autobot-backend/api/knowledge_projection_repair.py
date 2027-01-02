# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Administrator's route to rebuild what Redis holds about facts from the stored rows (#24338).

Included by ``api/knowledge_maintenance.py``, so it is served with the other knowledge repairs.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request

from api.schemas_knowledge_repair import ProjectionRepairRequest, ProjectionRepairResponse
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.leader_lease import LeaderLease
from knowledge.fact_repair import repair_fact_projections
from knowledge_factory import get_or_create_knowledge_base

router = APIRouter()

#: Held while a rebuild runs, in the knowledge database; it lapses by itself when its process dies.
_LEASE_KEY = "knowledge:projection-repair:lease"


@router.post("/rebuild-projections", response_model=ProjectionRepairResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="rebuild_fact_projections",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def start_projection_repair(
    req: Request,
    request_data: ProjectionRepairRequest | None = None,
    admin_check: bool = Depends(check_admin_permission),
):
    """Add the missing lookup entries and lists of stored facts and correct the counters. Deletes nothing.

    A fact Redis does not hold is restored only when ``confirm_restore`` and ``confirm_digest`` repeat the
    number and the digest the route answered for them.
    409 while another rebuild runs.
    """
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")
    lease = LeaderLease(_LEASE_KEY, database="knowledge", worker_id=uuid.uuid4().hex, label="fact projection repair")
    held = await lease.hold_or_refresh()
    if held is None:
        raise HTTPException(status_code=503, detail="Whether a rebuild is running cannot be told right now")
    if not held:
        raise HTTPException(status_code=409, detail="A rebuild is already running")
    asked = request_data or ProjectionRepairRequest()
    return await lease.run_while_held(lambda: repair_fact_projections(kb, asked.confirm_restore, asked.confirm_digest))
