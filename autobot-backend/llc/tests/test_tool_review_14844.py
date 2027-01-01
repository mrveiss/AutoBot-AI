# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Locked writes, nested meta skills, rounding and action keys (#14844, #14847, #14852).

SQLite has no row locks, so the lock is asserted on the statement; the re-read that goes with it
(``populate_existing``) is asserted on the stored result. Each test names the change that turns it red.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from llc.models.activity import LLCActivityLog
from llc.models.company_os import LLCProcess
from llc.models.company_tool import LLCCompanyTool
from llc.models.role_rate import LLCRoleRate
from llc.services.company_os.graph_types import GraphSpec
from llc.services.company_os.graphs import GraphService
from llc.services.company_os.processes import ProcessService
from llc.services.company_tool import CompanyToolService
from llc.services.role_rate import RoleRateService
from llc.services.tool_cost import validated_tool_cost
from llc.services.tool_registry_ref import require_action_keys
from llc.tests.test_tool_cost_14847 import _amounts, _cost, _price, _rollup
from llc.tests.test_tool_requirements_14844 import factory  # noqa: F401 - pytest fixture
from llc.tests.test_tool_requirements_14844 import registry  # noqa: F401 - pytest fixture
from llc.tests.test_tool_requirements_14844 import (
    ADMIN,
    COMPANY,
    client,
    process,
    role,
    workflow,
)


def _record_statements(session) -> list:  # noqa: ANN001
    """Every statement the session executes from here on."""
    seen: list = []
    real = session.execute

    async def _execute(statement, *args, **kwargs):  # noqa: ANN001, ANN202
        seen.append(statement)
        return await real(statement, *args, **kwargs)

    session.execute = _execute
    return seen


def _reads_of(statements: list, model) -> list:  # noqa: ANN001
    return [s for s in statements if getattr(s, "is_select", False) and s.column_descriptions[0].get("entity") is model]


def _assert_locked_re_read(statements: list, model) -> None:  # noqa: ANN001
    reads = _reads_of(statements, model)
    assert reads, "the write never read the row"
    assert reads[0]._for_update_arg is not None
    assert reads[0].get_execution_options().get("populate_existing") is True


@pytest.mark.asyncio
async def test_a_price_write_locks_the_row_and_reads_its_current_values(factory, registry) -> None:  # noqa: F811
    """Red when the write path reads without ``FOR UPDATE`` or keeps the session's older copy."""
    service = CompanyToolService()
    async with factory() as s:
        price = validated_tool_cost("10", "EUR", "month")
        await service.upsert(s, company_id=COMPANY, tool_name="crm", actor_user_id=ADMIN, cost=price)
        await s.commit()

    async with factory() as late:
        stale = await service.get(late, COMPANY, "crm")
        await late.commit()
        async with factory() as first:
            price = validated_tool_cost("20", "EUR", "year")
            await service.upsert(first, company_id=COMPANY, tool_name="crm", actor_user_id=ADMIN, cost=price)
            await first.commit()
        statements = _record_statements(late)
        price = validated_tool_cost("10", "USD", "month")
        await service.upsert(late, company_id=COMPANY, tool_name="crm", actor_user_id=ADMIN, cost=price)
        await late.commit()
    assert stale is not None

    _assert_locked_re_read(statements, LLCCompanyTool)
    async with factory() as s:
        row = await service.get(s, COMPANY, "crm")
        logged = (await s.execute(select(LLCActivityLog))).scalars().all()
    assert (row.cost_amount, row.cost_currency, row.cost_period) == (Decimal("10"), "USD", "month")
    last = next(r for r in logged if r.after_state["cost"]["currency"] == "USD")
    assert (last.before_state["cost"]["currency"], last.before_state["cost"]["period"]) == ("EUR", "year")


@pytest.mark.asyncio
async def test_a_rate_write_locks_the_row_and_reads_its_current_values(factory) -> None:  # noqa: F811
    """Red when ``set_rate`` reads without ``FOR UPDATE`` or keeps the session's older copy."""
    service, role_id = RoleRateService(), await role(factory)

    async def _set(session, amount: str, currency: str) -> None:  # noqa: ANN001
        await service.set_rate(
            session,
            company_id=COMPANY,
            role_id=role_id,
            hourly_rate=Decimal(amount),
            currency=currency,
            actor_user_id=ADMIN,
        )
        await session.commit()

    async with factory() as s:
        await _set(s, "10", "EUR")
    async with factory() as late:
        stale = await service.get(late, COMPANY, role_id)
        await late.commit()
        async with factory() as first:
            await _set(first, "20", "USD")
        statements = _record_statements(late)
        await _set(late, "10", "GBP")
    assert stale is not None

    _assert_locked_re_read(statements, LLCRoleRate)
    async with factory() as s:
        row = await service.get(s, COMPANY, role_id)
    assert (row.hourly_rate, row.currency) == (Decimal("10"), "GBP")


@pytest.mark.asyncio
@pytest.mark.parametrize("write", ["update", "delete"])
async def test_a_process_write_locks_the_row(factory, registry, write) -> None:  # noqa: F811
    """Red when update or delete reads the process without ``FOR UPDATE`` and ``populate_existing``."""
    await process(factory, None)
    async with factory() as s:
        key = (await s.execute(select(LLCProcess.process_key))).scalar_one()
        statements = _record_statements(s)
        if write == "update":
            await ProcessService().update(s, COMPANY, key, actor=ADMIN, required_tools=["crm"])
        else:
            await ProcessService().delete(s, COMPANY, key, actor=ADMIN)

    _assert_locked_re_read(statements, LLCProcess)


@pytest.mark.asyncio
async def test_a_tool_needed_two_meta_skills_down_warns(factory) -> None:  # noqa: F811
    """Red when validation looks only at the graph's own process nodes, or one call deep."""
    sales = await role(factory)
    inner = await workflow(factory, "inner", processes=[await process(factory, ["crm:send"])])
    await workflow(factory, "outer", calls=[inner])
    await workflow(factory, "wf", owner=sales)
    spec = GraphSpec(
        nodes=[
            {"key": "s", "kind": "start"},
            {"key": "m", "kind": "meta_skill", "meta_skill_id": "outer"},
            {"key": "e", "kind": "end", "end_outcome": "done"},
        ],
        transitions=[
            {"from_node": "s", "kind": "success", "to_node": "m"},
            {"from_node": "m", "kind": "success", "to_node": "e"},
        ],
    )

    async with factory() as s:
        report = await GraphService().validate_spec(s, COMPANY, "wf", spec)

    assert "node 'm': the owner role does not carry tool 'crm'" in report.warnings


@pytest.mark.asyncio
async def test_money_is_rounded_after_it_is_summed(factory, registry) -> None:  # noqa: F811
    """Red when a yearly price leaves unrounded, or each line is rounded before the sum (1.66)."""
    for tool in ("crm", "mail"):
        await _price(factory, tool, **_cost("10", period="year"))

    result = await _rollup(factory)

    assert [str(i.per_month) for i in result.totals.tools.items] == ["0.83", "0.83"]
    assert _amounts(result.totals.tools.per_currency) == {"EUR": Decimal("1.67")}
    assert [str(a.per_month) for a in result.totals.total.per_currency] == ["1.67"]


@pytest.mark.asyncio
async def test_usage_lists_an_owned_workflow_wherever_it_names_one(factory) -> None:  # noqa: F811
    """Red when ``workflow_ids`` lists attached workflows only while ``required_by`` also lists owned ones."""
    sales = await role(factory, "crm")
    await workflow(factory, "owned", processes=[await process(factory, ["crm"])], owner=sales)

    async with client(factory) as c:
        usage = (await c.get(f"/api/llc/tools/{COMPANY}/crm/usage")).json()

    assert usage["workflow_ids"] == ["owned"]
    assert usage["required_by"] == [{"role_id": str(sales), "workflow_id": "owned"}]


def test_an_action_key_has_one_colon_at_most(registry) -> None:  # noqa: F811
    """Red when ``crm:a:b`` is stored."""
    with pytest.raises(ValueError, match="one colon"):
        require_action_keys(["crm:a:b"])
