# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Administrator's route to rebuild what Redis holds about facts from the stored rows (#24338).

Included by ``api/knowledge_maintenance.py``, so it is served with the other knowledge repairs.
"""

from fastapi import APIRouter, Depends, HTTPException, Request

from api.schemas_knowledge_repair import ProjectionRepairResponse
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from knowledge.fact_repair import repair_fact_projections
from knowledge_factory import get_or_create_knowledge_base

router = APIRouter()


@router.post("/rebuild-projections", response_model=ProjectionRepairResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="rebuild_fact_projections",
    error_code_prefix="KNOWLEDGE_MAINTENANCE",
)
async def start_projection_repair(req: Request, admin_check: bool = Depends(check_admin_permission)):
    """Rebuild the lookup entries, lists and counters of stored facts. Deletes nothing."""
    kb = await get_or_create_knowledge_base(req.app, force_refresh=False)
    if kb is None:
        raise HTTPException(status_code=500, detail="Knowledge base not initialized")
    return await repair_fact_projections(kb)
