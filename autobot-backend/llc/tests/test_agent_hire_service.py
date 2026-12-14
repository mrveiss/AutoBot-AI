# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A hire made without approval writes its ``agent.hired`` row, naming the requester (#20101).

Built the way the hire route builds it: no log is injected, the row is read back from a real
(in-memory) database. The approval path writes its own row in ``approval_hooks`` (naming the approver).
"""

from __future__ import annotations

import uuid
from typing import AsyncIterator
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from llc.models.activity import LLCActivityLog
from llc.services.actor import ActivityRecordError
from llc.services.agent_hire_service import HirePayload, record_direct_hire
from llc.tests import _e2e_harness as harness

pytestmark = pytest.mark.asyncio

USER = uuid.uuid4()


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(  # canonical: ignore py-adhoc-db-engine (test-local engine)
        "sqlite+aiosqlite:///:memory:"
    )
    await harness.create_loop_schema(engine)
    factory = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local factory)
        engine, expire_on_commit=False, class_=AsyncSession
    )
    async with factory() as s:
        yield s
    await engine.dispose()


def _hire() -> HirePayload:
    return HirePayload(
        agent_id=str(uuid.uuid4()),
        agent_name="Worker A",
        org_role="worker",
        adapter_config={},
        model="m",
        instructions_file_path="AGENTS.md",
    )


async def test_a_direct_hire_writes_a_row_naming_the_user(session):  # noqa: ANN001
    company, node = uuid.uuid4(), uuid.uuid4()
    with patch("llc.services.activity_log.get_async_redis_client", AsyncMock(return_value=None)):
        await record_direct_hire(session, company, _hire(), node, USER)
    await session.commit()
    (row,) = (await session.execute(sa.select(LLCActivityLog))).scalars().all()
    assert (row.action, row.entity_type, row.entity_id) == ("agent.hired", "agent", node)
    assert (row.actor_type, row.actor_user_id, row.company_id) == ("user", USER, company)


async def test_a_failed_audit_write_fails_the_hire(session):  # noqa: ANN001
    with patch(
        "llc.services.agent_hire_service.LLCActivityLogService.record",
        AsyncMock(side_effect=RuntimeError("audit store down")),
    ):
        with pytest.raises(ActivityRecordError, match="audit store down"):
            await record_direct_hire(session, uuid.uuid4(), _hire(), uuid.uuid4(), USER)
