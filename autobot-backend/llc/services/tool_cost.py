# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a company pays for a tool (#14847).

A price is an amount, a currency and a period, all three or none. A per-seat period also
needs the number of seats before it says anything about a month: without it the monthly cost
is **not recorded**, never zero. ``0`` written down is a measurement (the tool is free).

Money is ``Decimal`` throughout. This module is pure: no I/O and no authorisation, which
``CompanyToolService.upsert`` does before it writes.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any, Dict, Optional

from ..models.company_tool import COST_PRECISION, COST_SCALE, LLCCompanyTool
from .company_os.errors import CompanyOsError
from .role_rate import normalise_currency
from .step_cost import MONTHS_PER_YEAR


class CostPeriod(str, Enum):
    """What one amount pays for."""

    MONTH = "month"
    YEAR = "year"
    SEAT_MONTH = "seat_month"
    SEAT_YEAR = "seat_year"


PER_SEAT = frozenset({CostPeriod.SEAT_MONTH, CostPeriod.SEAT_YEAR})
PER_YEAR = frozenset({CostPeriod.YEAR, CostPeriod.SEAT_YEAR})

#: The first amount ``NUMERIC(COST_PRECISION, COST_SCALE)`` cannot hold.
_AMOUNT_LIMIT = Decimal(10) ** (COST_PRECISION - COST_SCALE)


@dataclass(frozen=True)
class ToolCost:
    """One company's price for one tool."""

    amount: Decimal
    currency: str
    period: CostPeriod
    seats: Optional[int] = None

    @property
    def per_month(self) -> Optional[Decimal]:
        """The monthly cost, or ``None`` when a per-seat price has no seat count."""
        amount = self.amount
        if self.period in PER_SEAT:
            if self.seats is None:
                return None
            amount = amount * self.seats
        return amount / MONTHS_PER_YEAR if self.period in PER_YEAR else amount

    def as_record(self) -> Dict[str, Any]:
        """The activity-log form: the amount as a string, so no precision is lost."""
        return {
            "amount": str(self.amount),
            "currency": self.currency,
            "period": self.period.value,
            "seats": self.seats,
        }


def _amount(raw: Any) -> Decimal:
    try:
        value = Decimal(str(raw))
    except InvalidOperation as exc:
        raise CompanyOsError("a cost amount must be a number") from exc
    if not value.is_finite() or value < 0 or value >= _AMOUNT_LIMIT:
        raise CompanyOsError("a cost amount must be zero or positive and below ten thousand million")
    if value != value.quantize(Decimal(1).scaleb(-COST_SCALE)):
        raise CompanyOsError(f"a cost amount has at most {COST_SCALE} decimal places")
    return value


def validated_tool_cost(amount: Any, currency: Optional[str], period: Any, seats: Optional[int] = None) -> ToolCost:
    """A storable price, or a refusal saying which part is wrong."""
    if amount is None or period is None:
        raise CompanyOsError("a cost needs an amount, a currency and a period")
    try:
        chosen = CostPeriod(period)
    except ValueError as exc:
        raise CompanyOsError(f"a cost period is one of {[p.value for p in CostPeriod]}") from exc
    if seats is not None and seats < 0:
        raise CompanyOsError("seats cannot be negative")
    if seats is not None and chosen not in PER_SEAT:
        raise CompanyOsError("seats belong to a per-seat period")
    return ToolCost(_amount(amount), normalise_currency(currency), chosen, seats)


def stored_cost(overlay: LLCCompanyTool) -> Optional[ToolCost]:
    """The price on a row, or ``None`` when none is recorded."""
    if overlay.cost_amount is None:
        return None
    return ToolCost(Decimal(overlay.cost_amount), overlay.cost_currency, CostPeriod(overlay.cost_period), overlay.seats)


def write_cost(overlay: LLCCompanyTool, cost: Optional[ToolCost]) -> None:
    """Set an already validated price on a row; ``None`` clears all of it."""
    overlay.cost_amount = cost.amount if cost else None
    overlay.cost_currency = cost.currency if cost else None
    overlay.cost_period = cost.period.value if cost else None
    overlay.seats = cost.seats if cost else None
