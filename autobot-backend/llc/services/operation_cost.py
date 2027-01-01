# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The operation total: labour, tools, and what is not recorded (#14847).

Labour is the by-role buckets of the step rollup, where every step is counted once. Tools are
every tool the company's roles carry plus every tool it has recorded a price for, **each once**:
a licence is per company, however many roles share it.

Amounts are held per currency and never added across currencies. What is not recorded is
counted and named; it is never summed as zero, and each half says how much of it is known.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.company_tool import LLCCompanyTool
from .step_rollup import RollupBucket, _scoped_tool_rows
from .tool_cost import stored_cost


class Coverage(str, Enum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    NOT_RECORDED = "not_recorded"
    NOTHING_TO_COST = "nothing_to_cost"


@dataclass(frozen=True)
class ToolMonthly:
    """One tool's own monthly cost. ``per_month`` is ``None`` when not recorded."""

    name: str
    role_count: int
    currency: Optional[str] = None
    per_month: Optional[Decimal] = None


@dataclass
class CostHalf:
    """One half of the total: labour (counted in steps) or tools (counted in tools)."""

    amounts: Dict[str, Decimal] = field(default_factory=dict)
    costed: int = 0
    not_recorded: int = 0

    def add(self, currency: str, amount: Decimal) -> None:
        self.amounts[currency] = self.amounts.get(currency, Decimal(0)) + amount

    @property
    def coverage(self) -> Coverage:
        if not self.costed:
            return Coverage.NOT_RECORDED if self.not_recorded else Coverage.NOTHING_TO_COST
        return Coverage.PARTIAL if self.not_recorded else Coverage.COMPLETE


@dataclass
class OperationTotals:
    labour: CostHalf
    tools: CostHalf
    items: List[ToolMonthly]

    @property
    def amounts(self) -> Dict[str, Decimal]:
        """Labour plus tools, currency by currency."""
        total = CostHalf()
        for half in (self.labour, self.tools):
            for currency, amount in half.amounts.items():
                total.add(currency, amount)
        return total.amounts

    @property
    def missing(self) -> List[str]:
        """The halves with something not recorded."""
        halves = (("labour", self.labour), ("tools", self.tools))
        return [name for name, half in halves if half.not_recorded]

    @property
    def coverage(self) -> Coverage:
        both = CostHalf(
            costed=self.labour.costed + self.tools.costed,
            not_recorded=self.labour.not_recorded + self.tools.not_recorded,
        )
        return both.coverage


def _labour(by_role: List[RollupBucket]) -> CostHalf:
    half = CostHalf()
    for bucket in by_role:
        half.costed += bucket.costed
        half.not_recorded += bucket.not_costable
        for currency, amount in bucket.amounts.items():
            half.add(currency, amount)
    return half


def _monthly(name: str, role_count: int, overlay: Optional[LLCCompanyTool]) -> ToolMonthly:
    cost = stored_cost(overlay) if overlay else None
    per_month = cost.per_month if cost else None
    if per_month is None:
        return ToolMonthly(name, role_count)
    return ToolMonthly(name, role_count, cost.currency, per_month)


async def _tool_items(session: AsyncSession, company_id: uuid.UUID) -> List[ToolMonthly]:
    """Every tool carried by a role or priced by the company, once."""
    rows = await session.execute(select(LLCCompanyTool).where(LLCCompanyTool.company_id == company_id))
    overlays = {row.tool_name: row for row in rows.scalars()}
    carried: Dict[str, set] = {}
    for role_id, tool_name in await _scoped_tool_rows(session, company_id):
        carried.setdefault(tool_name, set()).add(role_id)
    priced = {name for name, row in overlays.items() if row.cost_amount is not None}
    return [_monthly(name, len(carried.get(name, ())), overlays.get(name)) for name in sorted(set(carried) | priced)]


async def operation_totals(
    session: AsyncSession, company_id: uuid.UUID, by_role: List[RollupBucket]
) -> OperationTotals:
    items = await _tool_items(session, company_id)
    tools = CostHalf()
    for item in items:
        if item.per_month is None:
            tools.not_recorded += 1
        else:
            tools.costed += 1
            tools.add(item.currency, item.per_month)
    return OperationTotals(labour=_labour(by_role), tools=tools, items=items)
