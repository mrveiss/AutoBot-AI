# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The tool catalogue: registry identity plus one company's own facts (#14852).

Three reads and one write.

``catalogue`` joins what the registry knows (name, description, tags) to what
this company recorded (URL, logo) and to how many roles carry the tool. The
join is a **left** join in spirit: a tool with no overlay row and no attachment
still appears, because the catalogue answers "what tools exist for this
company to use", not "what has already been filled in". Dropping the unfilled
ones would hide exactly the tools someone opened the catalogue to set up.

``usage`` answers the question the issue said could not be answered from the
tool's side: which roles carry this tool, and which workflows those roles run.
It needs no new table — ``llc_role_tools``, ``llc_role_workflows`` and ``workflows``
already hold it, and nothing had exposed the reverse direction. It issues one query,
not two, when nothing carries the tool.

``upsert`` records the company's facts, among them what it pays for the tool (#14847).
It validates the name against the
registry for the same reason attaching does: an overlay for a name that can
never be attached is a row nothing will ever read.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.activity import ActorType
from ..models.company_tool import LLCCompanyTool
from ..models.role_tool import LLCRoleTool
from .authz import require_company_admin
from .base import LLCServiceBase
from .company_os.errors import CompanyOsError
from .locked_row import locked_row_or_new
from .tool_cost import ToolCost, stored_cost, validated_tool_cost, write_cost
from .tool_registry_ref import RegisteredTool, registered_tools, require_registered_tool
from .tool_requirements import role_workflows

#: The field was not sent, so the stored value stays; ``None`` clears it.
NOT_SENT: Any = object()


def _overlay_snapshot(overlay: LLCCompanyTool) -> Dict[str, Any]:
    """The audited facts of an overlay row."""
    cost = stored_cost(overlay)
    return {
        "tool_name": overlay.tool_name,
        "url": overlay.url,
        "logo_url": overlay.logo_url,
        "cost": cost.as_record() if cost else None,
        "renewal_date": overlay.renewal_date.isoformat() if overlay.renewal_date else None,
    }


@dataclass(frozen=True)
class CatalogueEntry:
    """One tool as the catalogue presents it."""

    name: str
    description: str
    tags: tuple[str, ...]
    url: Optional[str]
    logo_url: Optional[str]
    #: How many roles carry this tool. Zero is meaningful — it is the
    #: difference between "nobody uses this yet" and "this does not exist".
    role_count: int
    #: ``None`` means not recorded, never free (#14847).
    cost: Optional[ToolCost] = None
    renewal_date: Optional[date] = None


class CompanyToolService(LLCServiceBase):
    """Read the tool catalogue for a company; record that company's own facts."""

    async def _record(
        self,
        session: AsyncSession,
        overlay: LLCCompanyTool,
        event_type: str,
        actor: Optional[uuid.UUID],
        after: Optional[Dict[str, Any]],
        before: Optional[Dict[str, Any]] = None,
    ) -> None:
        await self.activity_log.record(
            session=session,
            company_id=str(overlay.company_id),
            actor_type=ActorType.USER if actor else ActorType.SYSTEM,
            actor_id=str(actor) if actor else None,
            event_type=event_type,
            entity_type="llc_company_tool",
            entity_id=str(overlay.id),
            before=before,
            after=after,
        )

    async def get(
        self, session: AsyncSession, company_id: uuid.UUID, tool_name: str, *, lock: bool = False
    ) -> Optional[LLCCompanyTool]:
        """This company's overlay row for one tool, or None when none exists.

        ``lock`` is for a write: ``FOR UPDATE``, and the row's values replace any the session already
        holds. The ORM writes only the columns that differ from what was loaded, so writing from a
        stale copy would mix two people's changes into a row neither of them entered.
        """
        stmt = select(LLCCompanyTool).where(
            LLCCompanyTool.company_id == company_id,
            LLCCompanyTool.tool_name == tool_name,
        )
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def _overlays(self, session: AsyncSession, company_id: uuid.UUID) -> Dict[str, LLCCompanyTool]:
        result = await session.execute(select(LLCCompanyTool).where(LLCCompanyTool.company_id == company_id))
        return {row.tool_name: row for row in result.scalars()}

    async def _role_counts(self, session: AsyncSession, company_id: uuid.UUID) -> Dict[str, int]:
        result = await session.execute(
            select(LLCRoleTool.tool_name, func.count(LLCRoleTool.role_id.distinct()))
            .where(LLCRoleTool.company_id == company_id)
            .group_by(LLCRoleTool.tool_name)
        )
        return {name: count for name, count in result.all()}

    @staticmethod
    def _entry(tool: RegisteredTool, overlay: Optional[LLCCompanyTool], role_count: int) -> CatalogueEntry:
        return CatalogueEntry(
            name=tool.name,
            description=tool.description,
            tags=tool.tags,
            url=overlay.url if overlay else None,
            logo_url=overlay.logo_url if overlay else None,
            role_count=role_count,
            cost=stored_cost(overlay) if overlay else None,
            renewal_date=overlay.renewal_date if overlay else None,
        )

    async def catalogue(self, session: AsyncSession, company_id: uuid.UUID) -> List[CatalogueEntry]:
        """Every registered tool, carrying this company's facts where recorded.

        Driven by the registry, not by the overlay table: a tool nobody has
        recorded anything about is still a tool this company can attach.
        """
        tools = registered_tools()
        overlays = await self._overlays(session, company_id)
        counts = await self._role_counts(session, company_id)
        return [self._entry(tools[name], overlays.get(name), counts.get(name, 0)) for name in sorted(tools)]

    async def usage(self, session: AsyncSession, company_id: uuid.UUID, tool_name: str) -> Dict[str, List[str]]:
        """Which roles carry this tool, and which workflows those roles run or own.

        "In charge of" is ``tool_requirements.role_workflows``, the same list the shortfall and the
        detach warning use. Every query is scoped by ``company_id`` — a dropped filter
        reports another company's roles as carrying this tool.

        The workflow lookup is skipped when no role carries the tool. That is a
        saved round trip, **not** a correctness guard: SQLAlchemy renders
        ``in_([])`` as an empty-set expression that is correctly empty on every
        dialect. An earlier revision of this docstring claimed the short-circuit
        prevented an empty ``IN ()`` from matching every row; mutation testing
        showed removing the short-circuit changed no result, which is exactly
        what that claim would have denied.
        """
        role_rows = await session.execute(
            select(LLCRoleTool.role_id).where(
                LLCRoleTool.company_id == company_id,
                LLCRoleTool.tool_name == tool_name,
            )
        )
        role_ids = [row[0] for row in role_rows.all()]
        if not role_ids:
            return {"role_ids": [], "workflow_ids": []}

        carriers = set(role_ids)
        pairs = await role_workflows(session, company_id)
        return {
            "role_ids": [str(role_id) for role_id in role_ids],
            "workflow_ids": sorted({workflow_id for role_id, _name, workflow_id in pairs if role_id in carriers}),
        }

    @staticmethod
    def _apply(overlay: LLCCompanyTool, url: Any, logo_url: Any, cost: Any, renewal_date: Any) -> None:
        """Set the fields that were sent; ``NOT_SENT`` ones keep their stored value."""
        for field_name, value in (("url", url), ("logo_url", logo_url), ("renewal_date", renewal_date)):
            if value is not NOT_SENT:
                setattr(overlay, field_name, value)
        if cost is not NOT_SENT:
            write_cost(overlay, cost)

    async def upsert(
        self,
        session: AsyncSession,
        *,
        company_id: uuid.UUID,
        tool_name: str,
        actor_user_id: uuid.UUID,
        url: Optional[str] = NOT_SENT,
        logo_url: Optional[str] = NOT_SENT,
        cost: Optional[ToolCost] = NOT_SENT,
        renewal_date: Optional[date] = NOT_SENT,
    ) -> LLCCompanyTool:
        """Record or update this company's facts about one registered tool."""
        if company_id is None:
            raise CompanyOsError("company_id is required")

        await require_company_admin(session, company_id, actor_user_id, for_update=True)
        cleaned = require_registered_tool(tool_name)
        if cost is not NOT_SENT and cost is not None:
            # Refused before any row is made.
            cost = validated_tool_cost(cost.amount, cost.currency, cost.period, cost.seats)

        overlay, created = await locked_row_or_new(
            session,
            lambda: self.get(session, company_id, cleaned, lock=True),
            lambda: LLCCompanyTool(company_id=company_id, tool_name=cleaned),
        )
        before = None if created else _overlay_snapshot(overlay)
        self._apply(overlay, url, logo_url, cost, renewal_date)
        await session.flush()
        await self._record(
            session,
            overlay,
            "company_tool.created" if created else "company_tool.updated",
            actor_user_id,
            _overlay_snapshot(overlay),
            before,
        )
        return overlay
