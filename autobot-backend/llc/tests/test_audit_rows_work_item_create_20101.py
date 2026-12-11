# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``WorkItemService.create`` writes ``work_item.created`` naming its actor (#20101)."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa

from llc.models.enums import WorkItemType
from llc.models.work_item import LLCWorkItem
from llc.services.actor import ActivityRecordError
from llc.services.work_item_service import WorkItemService
from llc.tests import _e2e_harness as harness
from llc.tests.test_audit_rows_by_default_20101 import USER, _no_network, _rows, session  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _create(db, service, company: str, **who):  # noqa: ANN001, ANN202
    project_id = await harness.seed_project(db, company)
    return await service.create(
        db, company_id=company, type=WorkItemType.TASK, title="Ship", project_id=project_id, **who
    )


async def test_creating_a_work_item_names_the_acting_user(session):  # noqa: ANN001, F811
    company = str(uuid.uuid4())
    item = await _create(session, WorkItemService(), company, actor_user_id=USER)
    await session.commit()
    (row,) = [r for r in await _rows(session) if r.action == "work_item.created"]
    assert (row.entity_id, str(row.actor_user_id), row.actor_type) == (item.id, USER, "user")
    assert row.after_state["title"] == "Ship"


async def test_the_creator_is_the_actor_when_none_is_named(session):  # noqa: ANN001, F811
    await _create(session, WorkItemService(), str(uuid.uuid4()), created_by_user_id=USER)
    (row,) = [r for r in await _rows(session) if r.action == "work_item.created"]
    assert str(row.actor_user_id) == USER


async def test_a_work_item_created_without_an_actor_is_the_systems_act(session):  # noqa: ANN001, F811
    await _create(session, WorkItemService(), str(uuid.uuid4()))
    (row,) = [r for r in await _rows(session) if r.action == "work_item.created"]
    assert (row.actor_type, row.actor_user_id) == ("system", None)


async def test_a_failed_audit_write_fails_the_work_item_create(session):  # noqa: ANN001, F811
    service = WorkItemService()
    service.activity_log.record = AsyncMock(side_effect=RuntimeError("audit store down"))
    with pytest.raises(ActivityRecordError):
        await _create(session, service, str(uuid.uuid4()), actor_user_id=USER)
    await session.rollback()
    assert (await session.execute(sa.select(LLCWorkItem))).first() is None
