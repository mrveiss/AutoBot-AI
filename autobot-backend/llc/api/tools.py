# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Company tool catalogue routes (#14852).

Route group: ``/llc/tools/{company_id}``

Reads and one write over :class:`CompanyToolService`. The catalogue is
driven by the tool registry and carries this company's own URL and logo where
they have been recorded; ``usage`` answers "which roles carry this tool, and
which workflows do those roles run", which was previously only answerable by
scanning every role.

Scoping is applied twice, deliberately, as everywhere else on this surface:
:func:`assert_company_access` rejects a caller reaching outside their own
company, and every service query carries its own ``WHERE company_id``. A route
guard and a row filter fail in different ways, and a test exercising one cannot
see the other.

``actor`` always comes from the authenticated session, never the request body.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.user_management.dependencies import get_current_user, require_org_context
from autobot_shared.singleton_factory import lazy_singleton
from llc.deps import SESSION_DEP, assert_company_access
from user_management.services import TenantContext

from ..models.company_tool import URL_LENGTH
from ..services.authz import NotAuthorisedError
from ..services.company_tool import CatalogueEntry, CompanyToolService
from ..services.tool_cost import CostPeriod, ToolCost
from ..services.tool_registry_ref import ToolRegistryUnavailable
from ..services.tool_requirements import ShortfallState, detach_impact, role_shortfall
from ._common import actor_id, bad_request, forbidden, registry_unavailable

router = APIRouter(prefix="/tools", tags=["llc-tools"])

#: The largest value the ``seats`` integer column holds.
MAX_SEATS = 2**31 - 1

_get_tools = lazy_singleton(CompanyToolService)


class ToolPriceBody(BaseModel):
    """What the company pays for a tool (#14847). ``seats`` is for the per-seat periods."""

    amount: Decimal
    currency: str = Field(max_length=3)
    period: CostPeriod
    seats: Optional[int] = Field(default=None, ge=0, le=MAX_SEATS)


class ToolCatalogueEntry(BaseModel):
    """One tool: registry identity, this company's facts, and its reach."""

    name: str
    description: str
    #: The registry's ``tags``. This is the grouping — #14852 asked for a
    #: ``group`` field and the registry already documents tags as exactly that.
    tags: List[str]
    url: Optional[str] = None
    logo_url: Optional[str] = None
    role_count: int
    #: Null means not recorded, never free.
    cost: Optional[ToolPriceBody] = None
    renewal_date: Optional[date] = None


class RoleWorkflowRef(BaseModel):
    role_id: str
    workflow_id: str


class ToolUsage(BaseModel):
    """Which roles carry a tool, which workflows they run, and which of those need it."""

    role_ids: List[str]
    workflow_ids: List[str]
    #: Detaching the tool from the role leaves this workflow short (#14844).
    required_by: List[RoleWorkflowRef] = Field(default_factory=list)
    #: Requirements not fully declared: detaching cannot be called safe for these.
    not_measured: List[RoleWorkflowRef] = Field(default_factory=list)


class ToolShortfallRow(BaseModel):
    role_id: str
    role_name: str
    workflow_id: str
    state: ShortfallState
    missing: List[str]
    #: False when a step declares nothing, so ``missing`` may not be all of it.
    measured: bool


class ToolShortfall(BaseModel):
    rows: List[ToolShortfallRow]


class ToolOverlayUpdate(BaseModel):
    """This company's own facts about a tool. A field left out keeps its value; null clears it."""

    url: Optional[str] = Field(default=None, max_length=URL_LENGTH)
    logo_url: Optional[str] = Field(default=None, max_length=URL_LENGTH)
    cost: Optional[ToolPriceBody] = None
    renewal_date: Optional[date] = None

    def changes(self) -> dict:
        """The sent fields, as ``CompanyToolService.upsert`` takes them."""
        sent = {name: getattr(self, name) for name in self.model_fields_set}
        if sent.get("cost") is not None:
            sent["cost"] = ToolCost(**sent["cost"].model_dump())
        return sent


def _entry_out(entry: CatalogueEntry) -> ToolCatalogueEntry:
    cost = entry.cost
    return ToolCatalogueEntry(
        name=entry.name,
        description=entry.description,
        tags=list(entry.tags),
        url=entry.url,
        logo_url=entry.logo_url,
        role_count=entry.role_count,
        cost=(
            ToolPriceBody(amount=cost.amount, currency=cost.currency, period=cost.period, seats=cost.seats)
            if cost
            else None
        ),
        renewal_date=entry.renewal_date,
    )


@router.get("/{company_id}", response_model=List[ToolCatalogueEntry])
async def list_tools(
    company_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> List[ToolCatalogueEntry]:
    assert_company_access(ctx, company_id)
    try:
        entries = await _get_tools().catalogue(session, company_id)
    except ToolRegistryUnavailable as exc:
        raise registry_unavailable(exc) from exc
    return [_entry_out(entry) for entry in entries]


@router.get("/{company_id}/shortfall", response_model=ToolShortfall)
async def tool_shortfall(
    company_id: uuid.UUID,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ToolShortfall:
    """Every (role, workflow) of the company: equipped, missing tools, or not measured (#14844)."""
    assert_company_access(ctx, company_id)
    rows = [
        ToolShortfallRow(
            role_id=str(row.role_id),
            role_name=row.role_name,
            workflow_id=row.workflow_id,
            state=row.state,
            missing=list(row.missing),
            measured=row.measured,
        )
        for row in await role_shortfall(session, company_id)
    ]
    return ToolShortfall(rows=rows)


@router.get("/{company_id}/{tool_name}/usage", response_model=ToolUsage)
async def tool_usage(
    company_id: uuid.UUID,
    tool_name: str,
    session: AsyncSession = SESSION_DEP,
    _current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ToolUsage:
    assert_company_access(ctx, company_id)
    usage = await _get_tools().usage(session, company_id, tool_name)
    impact = await detach_impact(session, company_id, tool_name)
    refs = {
        key: [RoleWorkflowRef(role_id=str(role_id), workflow_id=workflow_id) for role_id, workflow_id in pairs]
        for key, pairs in impact.items()
    }
    return ToolUsage(role_ids=usage["role_ids"], workflow_ids=usage["workflow_ids"], **refs)


@router.put("/{company_id}/{tool_name}", response_model=ToolCatalogueEntry)
async def upsert_tool_overlay(
    company_id: uuid.UUID,
    tool_name: str,
    payload: ToolOverlayUpdate,
    session: AsyncSession = SESSION_DEP,
    current_user: dict = Depends(get_current_user),
    ctx: TenantContext = Depends(require_org_context),
) -> ToolCatalogueEntry:
    assert_company_access(ctx, company_id)
    try:
        await _get_tools().upsert(
            session,
            company_id=company_id,
            tool_name=tool_name,
            actor_user_id=actor_id(current_user),
            **payload.changes(),
        )
        await session.commit()
        entries = await _get_tools().catalogue(session, company_id)
    except ToolRegistryUnavailable as exc:
        raise registry_unavailable(exc) from exc
    except NotAuthorisedError as exc:
        raise forbidden(exc) from exc
    except ValueError as exc:
        raise bad_request(exc) from exc

    match = next(entry for entry in entries if entry.name == tool_name.strip())
    return _entry_out(match)
