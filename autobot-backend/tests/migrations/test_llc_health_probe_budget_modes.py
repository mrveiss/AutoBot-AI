# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The LLC health probe grades a used-up budget once, in dollars mode and in tokens mode (#22824).

A budget-exhausted agent stops running by design, so its stale heartbeat must not read as
overdue-critical; the used-up budget is graded via ``budget_exhausted_companies`` instead. Both
queries embed ONE mode-aware predicate, and these tests run the real SQL against a migrated
Postgres (the migration-matrix database) so the exclusion and the grading cannot drift apart.
"""

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.migrations.conftest import requires_postgres, run_alembic

pytestmark = [pytest.mark.asyncio, pytest.mark.migration_gate, requires_postgres]

#: Far past the critical threshold (3x the default cron interval).
_STALE = timedelta(hours=10)


@pytest.fixture()
async def probe_db(fresh_db_url, monkeypatch):
    assert run_alembic(["upgrade", "head"], fresh_db_url).returncode == 0
    engine = create_async_engine(fresh_db_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("llc.health.probe.get_async_session_factory", lambda: sessions)
    yield sessions
    await engine.dispose()


async def _seed_stale_agent(sessions, company: uuid.UUID, slug: str, **budget) -> None:  # noqa: ANN001
    """One heartbeat-enabled agent with a stale heartbeat, plus a budget row when *budget* is given."""
    from llc.models.budget import LLCAgentBudget
    from models.agent_org import AgentOrgNode

    async with sessions() as session:
        session.add(
            AgentOrgNode(
                id=uuid.uuid4(),
                agent_id=slug,
                name=slug,
                company_id=company,
                heartbeat_cron="0 * * * *",
                heartbeat_enabled=True,
                last_heartbeat_at=datetime.now(tz=timezone.utc) - _STALE,
            )
        )
        if budget:
            session.add(LLCAgentBudget(company_id=str(company), agent_id=slug, **budget))
        await session.commit()


_EXHAUSTED_BUDGETS = {
    "dollars": {"budget_mode": "dollars", "budget_limit": Decimal("10"), "budget_spent": Decimal("10")},
    # Tokens exhausted while dollar spend stays under its limit: the case the old dollars-only grading missed.
    "tokens": {
        "budget_mode": "tokens",
        "budget_limit": Decimal("10"),
        "budget_spent": Decimal("1"),
        "token_limit": 1000,
        "tokens_spent": 1000,
    },
}


@pytest.mark.parametrize("mode", sorted(_EXHAUSTED_BUDGETS))
async def test_exhausted_agent_is_graded_by_budget_not_overdue(probe_db, mode):
    from llc.health.probe import _budget_counts, _count_overdue_agents

    await _seed_stale_agent(probe_db, uuid.uuid4(), f"spent-{mode}", **_EXHAUSTED_BUDGETS[mode])

    assert await _count_overdue_agents() == (0, 0)
    assert await _budget_counts() == (0, 1)


@pytest.mark.parametrize("mode", sorted(_EXHAUSTED_BUDGETS))
async def test_stale_agent_with_budget_left_is_still_overdue_critical(probe_db, mode):
    from llc.health.probe import _budget_counts, _count_overdue_agents

    budget = dict(_EXHAUSTED_BUDGETS[mode], budget_spent=Decimal("1"), tokens_spent=1)
    await _seed_stale_agent(probe_db, uuid.uuid4(), f"live-{mode}", **budget)
    await _seed_stale_agent(probe_db, uuid.uuid4(), f"unbudgeted-{mode}")

    assert await _count_overdue_agents() == (0, 2)
    assert await _budget_counts() == (0, 0)
