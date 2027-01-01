# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""What a tool costs, and what the operation total says (#14847).

Each test names the change that turns it red.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from llc.api.costs import step_rollup
from llc.models.activity import LLCActivityLog
from llc.models.role_rate import LLCRoleRate
from llc.models.role_workflow import LLCRoleWorkflow
from llc.services.tool_cost import validated_tool_cost
from llc.tests.test_tool_requirements_14844 import factory  # noqa: F401 - pytest fixture
from llc.tests.test_tool_requirements_14844 import registry  # noqa: F401 - pytest fixture
from llc.tests.test_tool_requirements_14844 import (
    ADMIN,
    COMPANY,
    MEMBER,
    attach,
    client,
    role,
)
from user_management.services import TenantContext


async def _labour(maker, role_id: uuid.UUID) -> None:
    """One step of 30 minutes, ten times a month, at 120 EUR an hour: 600 EUR."""
    await attach(maker, role_id, f"wf-{role_id}")
    async with maker() as s:
        s.add(
            LLCRoleRate(
                id=uuid.uuid4(), company_id=COMPANY, role_id=role_id, hourly_rate=Decimal("120"), currency="EUR"
            )
        )
        await s.flush()
        step = (await s.execute(select(LLCRoleWorkflow).where(LLCRoleWorkflow.role_id == role_id))).scalar_one()
        step.estimated_minutes, step.runs_per_month = 30, 10
        await s.commit()


async def _price(maker, tool: str, user: uuid.UUID = ADMIN, **body):
    async with client(maker, user=user) as c:
        return await c.put(f"/api/llc/tools/{COMPANY}/{tool}", json=body)


async def _rollup(maker):
    ctx = TenantContext(org_id=COMPANY, user_id=ADMIN, is_platform_admin=False)
    async with maker() as s:
        return await step_rollup(company_id=str(COMPANY), session=s, _current_user={}, ctx=ctx)


def _amounts(rows) -> dict:
    return {row.currency: row.per_month for row in rows}


def _cost(amount: str, period: str = "month", currency: str = "EUR", **extra) -> dict:
    return {"cost": {"amount": amount, "currency": currency, "period": period, **extra}}


@pytest.mark.parametrize(
    ("period", "seats", "per_month"),
    [
        ("month", None, Decimal("24")),
        ("year", None, Decimal("2")),
        ("seat_month", 3, Decimal("72")),
        ("seat_year", 3, Decimal("6")),
        ("seat_month", None, None),
        ("seat_month", 0, Decimal("0")),
    ],
)
def test_a_period_gives_one_month_or_nothing(period, seats, per_month) -> None:
    """Red when a per-seat price without seats becomes 0, or a year is not divided by twelve."""
    assert validated_tool_cost("24", "eur", period, seats).per_month == per_month


@pytest.mark.parametrize(
    ("amount", "currency", "period", "seats"),
    [
        ("-1", "EUR", "month", None),
        ("1.005", "EUR", "month", None),
        ("NaN", "EUR", "month", None),
        ("1", "EURO", "month", None),
        ("1", "EUR", "week", None),
        ("1", "EUR", "month", 2),
    ],
)
def test_a_price_that_cannot_be_stored_as_written_is_refused(amount, currency, period, seats) -> None:
    """Red when the database is left to round or accept it."""
    with pytest.raises(ValueError):
        validated_tool_cost(amount, currency, period, seats)


@pytest.mark.asyncio
async def test_a_price_has_a_currency_and_a_period_and_is_logged(factory, registry) -> None:  # noqa: F811
    """Red when set, change or clear leaves no activity row with the old and new price."""
    await _price(factory, "crm", **_cost("10"), renewal_date="2027-03-01")
    changed = await _price(factory, "crm", **_cost("12.50", currency="usd"))
    cleared = await _price(factory, "crm", cost=None)

    assert changed.json()["cost"] == {"amount": "12.50", "currency": "USD", "period": "month", "seats": None}
    assert changed.json()["renewal_date"] == "2027-03-01"
    assert cleared.json()["cost"] is None
    async with factory() as s:
        rows = (await s.execute(select(LLCActivityLog))).scalars().all()
    logged = [((r.before_state or {}).get("cost"), r.after_state["cost"]) for r in rows]
    assert len(logged) == 3
    assert any(before and after is None and before["currency"] == "USD" for before, after in logged)


@pytest.mark.asyncio
async def test_only_an_owner_or_admin_records_a_price(factory, registry) -> None:  # noqa: F811
    """Red when the write loses its company-admin gate."""
    assert (await _price(factory, "crm", user=MEMBER, **_cost("10"))).status_code == 403


@pytest.mark.asyncio
async def test_labour_costed_and_tool_not_recorded_says_so(factory) -> None:  # noqa: F811
    """Red when an unpriced tool is summed as zero or the total reads as complete."""
    await _labour(factory, await role(factory, "crm"))

    result = await _rollup(factory)

    assert _amounts(result.totals.labour.per_currency) == {"EUR": Decimal("600")}
    assert result.totals.labour.coverage == "complete"
    assert result.totals.tools.per_currency == []
    assert (result.totals.tools.coverage, result.totals.tools.not_recorded) == ("not_recorded", 1)
    assert (result.totals.total.coverage, result.totals.total.missing) == ("partial", ["tools"])
    assert result.bucket_basis == "labour"
    assert result.by_tool[0].tool_cost.per_month is None


@pytest.mark.asyncio
async def test_a_shared_tool_is_paid_for_once(factory, registry) -> None:  # noqa: F811
    """Red when the tool half is summed from the by-tool buckets, once per role."""
    for name in ("One", "Two"):
        await _labour(factory, await role(factory, "crm", name=name))
    await _price(factory, "crm", **_cost("100"))

    result = await _rollup(factory)

    assert _amounts(result.totals.tools.per_currency) == {"EUR": Decimal("100")}
    assert _amounts(result.totals.total.per_currency) == {"EUR": Decimal("1300")}
    assert result.totals.tools.items[0].role_count == 2
    bucket = result.by_tool[0]
    assert (bucket.per_month, bucket.tool_cost.per_month) == (Decimal("1200"), Decimal("100"))


@pytest.mark.asyncio
async def test_currencies_are_never_added_and_an_unused_price_still_counts(factory, registry) -> None:  # noqa: F811
    """Red when amounts are summed across currencies, or a priced tool no role carries drops out."""
    await _labour(factory, await role(factory))
    await _price(factory, "mail", **_cost("5", currency="USD"))

    result = await _rollup(factory)

    assert _amounts(result.totals.total.per_currency) == {"EUR": Decimal("600"), "USD": Decimal("5")}
    assert [(i.name, i.role_count) for i in result.totals.tools.items] == [("mail", 0)]
