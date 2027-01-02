# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The company's default time zone (#18432): what a new schedule starts with.

Any member of the company reads it; its owner sets it. Every stored schedule carries its own zone, so a
change here moves nothing that already exists.

Routes: GET and PUT ``/companies/{company_id}/timezone``.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.logging_manager import get_logger
from autobot_shared.schedule_spec import ScheduleError, schedule_zone
from llc.deps import SESSION_DEP, assert_company_access
from user_management.models.organization import Organization
from user_management.services import TenantContext

from ..models.company import CompanyTimezoneRead, CompanyTimezoneWrite
from ..models.enums import MembershipRole
from ..services.authz import membership_role

logger = get_logger(__name__)
router = APIRouter(tags=["llc-companies"])


async def _is_owner(session: AsyncSession, ctx: TenantContext, company_id: uuid.UUID) -> bool:
    if ctx.is_platform_admin:
        return True
    if ctx.user_id is None:
        return False
    role = await membership_role(session, company_id, ctx.user_id, for_update=False)
    return role == MembershipRole.OWNER.value


async def _company(session: AsyncSession, company_id: uuid.UUID) -> Organization:
    company = await session.get(Organization, company_id)
    if company is None:
        raise HTTPException(status_code=404, detail="Company not found")
    return company


@router.get("/companies/{company_id}/timezone", response_model=CompanyTimezoneRead)
async def get_company_timezone(
    company_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> CompanyTimezoneRead:
    assert_company_access(ctx, company_id)
    company = await _company(session, company_id)
    return CompanyTimezoneRead(timezone=company.timezone, can_edit=await _is_owner(session, ctx, company_id))


@router.put("/companies/{company_id}/timezone", response_model=CompanyTimezoneRead)
async def set_company_timezone(
    company_id: uuid.UUID,
    body: CompanyTimezoneWrite,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> CompanyTimezoneRead:
    assert_company_access(ctx, company_id)
    if not await _is_owner(session, ctx, company_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only a company owner may set the time zone")
    try:
        schedule_zone(body.timezone)
    except ScheduleError as refused:
        raise HTTPException(status_code=422, detail={"error_code": refused.code, "error_params": {}}) from None
    company = await _company(session, company_id)
    company.timezone = body.timezone
    await session.commit()
    logger.info("Company %s default time zone set by %s", company_id, ctx.user_id)
    return CompanyTimezoneRead(timezone=body.timezone, can_edit=True)
