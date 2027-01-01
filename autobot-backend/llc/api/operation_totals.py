# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response models for the operation total on ``/llc/costs/step-rollup`` (#14847)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Dict, List, Optional

from pydantic import BaseModel

from llc.models.company_tool import COST_SCALE
from llc.services.operation_cost import CostHalf, OperationTotals, ToolMonthly

_CENT = Decimal(1).scaleb(-COST_SCALE)


class CurrencyAmountOut(BaseModel):
    """A monthly amount in exactly one currency."""

    currency: str
    per_month: Decimal


def currency_amounts(amounts: Dict[str, Decimal]) -> List[CurrencyAmountOut]:
    return [CurrencyAmountOut(currency=code, per_month=amounts[code]) for code in sorted(amounts)]


def _money(amount: Decimal) -> Decimal:
    """Two places, halves up. Applied to a finished figure only: sums are made from unrounded amounts."""
    return amount.quantize(_CENT, rounding=ROUND_HALF_UP)


def _rounded(amounts: Dict[str, Decimal]) -> List[CurrencyAmountOut]:
    return currency_amounts({code: _money(amount) for code, amount in amounts.items()})


class ToolMonthlyOut(BaseModel):
    """One tool's own cost. ``per_month`` null means not recorded, never free."""

    name: str
    role_count: int
    currency: Optional[str]
    per_month: Optional[Decimal]


class CostHalfOut(BaseModel):
    """``per_currency`` is empty when nothing is recorded; no zero stands in for it."""

    per_currency: List[CurrencyAmountOut]
    costed: int
    not_recorded: int
    coverage: str


class ToolsHalfOut(CostHalfOut):
    items: List[ToolMonthlyOut]


class TotalOut(BaseModel):
    per_currency: List[CurrencyAmountOut]
    coverage: str
    #: "labour" and/or "tools": the halves with something not recorded.
    missing: List[str]


class OperationTotalsOut(BaseModel):
    #: Counted in steps.
    labour: CostHalfOut
    #: Counted in tools, each tool once.
    tools: ToolsHalfOut
    total: TotalOut


def tool_monthly_out(item: ToolMonthly) -> ToolMonthlyOut:
    per_month = None if item.per_month is None else _money(item.per_month)
    return ToolMonthlyOut(name=item.name, role_count=item.role_count, currency=item.currency, per_month=per_month)


def _half(half: CostHalf) -> dict:
    return {
        "per_currency": _rounded(half.amounts),
        "costed": half.costed,
        "not_recorded": half.not_recorded,
        "coverage": half.coverage.value,
    }


def operation_totals_out(totals: OperationTotals) -> OperationTotalsOut:
    return OperationTotalsOut(
        labour=CostHalfOut(**_half(totals.labour)),
        tools=ToolsHalfOut(items=[tool_monthly_out(i) for i in totals.items], **_half(totals.tools)),
        total=TotalOut(
            per_currency=_rounded(totals.amounts),
            coverage=totals.coverage.value,
            missing=totals.missing,
        ),
    )
