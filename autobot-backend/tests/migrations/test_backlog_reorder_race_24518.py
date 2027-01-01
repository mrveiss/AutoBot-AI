# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Two people who reorder one backlog at once leave one consistent order (#24518).

Session A reorders and keeps its transaction open; session B reorders too and must be seen waiting on A before
A commits. SQLite has no advisory locks, so this needs the real Postgres of the migration gate
(``AUTOBOT_MIGRATION_TEST_ADMIN_URL``).
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.migrations.conftest import requires_postgres, run_alembic
from tests.migrations.test_membership_lock_19985 import _backend_pid, _wait_until_blocked_on

pytestmark = [pytest.mark.asyncio, pytest.mark.migration_gate, requires_postgres]


@pytest.fixture()
async def maker(fresh_db_url):  # noqa: ANN001,ANN201
    assert run_alembic(["upgrade", "head"], fresh_db_url).returncode == 0
    engine = create_async_engine(fresh_db_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _seed(maker) -> tuple[str, list[str]]:  # noqa: ANN001
    """A company and four backlog items, oldest first, none reordered yet."""
    from llc.models.company import CompanyCreate
    from llc.models.enums import WorkItemType
    from llc.models.work_item import LLCWorkItem
    from llc.services.company import CompanyService

    tag, started = uuid.uuid4().hex[:6], datetime(2020, 1, 1, tzinfo=timezone.utc)
    ids = [uuid.uuid4() for _ in range(4)]
    async with maker() as session:
        org = await CompanyService(session).create(CompanyCreate(name=f"co {tag}", slug=f"co-{tag}"))
        for number, item_id in enumerate(ids):
            session.add(
                LLCWorkItem(
                    id=item_id,
                    company_id=org.id,
                    identifier=f"{tag}-{number}",
                    type=WorkItemType.TASK.value,
                    title=f"Item {number}",
                    created_at=started + timedelta(seconds=number),
                )
            )
        await session.commit()
    return str(org.id), [str(item_id) for item_id in ids]


async def _reorder(session, company: str, ids: list[str]) -> None:  # noqa: ANN001
    from llc.services.backlog import BacklogService

    await BacklogService(activity_log=MagicMock(record=AsyncMock())).bulk_reorder(session, company, ids)


async def _late_reorder(maker, company: str, ids: list[str]) -> None:  # noqa: ANN001
    async with maker() as session:
        await _reorder(session, company, ids)
        await session.commit()


async def test_the_second_reorder_waits_and_builds_on_the_first(maker):  # noqa: ANN001
    from llc.models.work_item import LLCWorkItem

    company, (a, b, c, d) = await _seed(maker)
    async with maker() as first:
        await _reorder(first, company, [c, b, a])
        pid = await _backend_pid(first)
        late = asyncio.create_task(_late_reorder(maker, company, [a, c]))
        try:
            await _wait_until_blocked_on(maker, pid, late)
            await first.commit()
            await late
        finally:
            if not late.done():
                late.cancel()
                await asyncio.gather(late, return_exceptions=True)

    query = sa.select(LLCWorkItem.id, LLCWorkItem.backlog_position).order_by(LLCWorkItem.backlog_position)
    async with maker() as session:
        rows = (await session.execute(query)).all()
    # The first left c, b, a, d; the second refills the slots of c and a in it: a, b, c, d.
    assert [(str(row.id), row.backlog_position) for row in rows] == [(a, 0), (b, 1), (c, 2), (d, 3)]
