# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Services that set a row's id themselves set a time-ordered one (#15941)."""

import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.services import project_backfill
from llc.services.ai_lines import record_approved_line
from llc.services.api_key import _build_key
from llc.services.budget import _default_budget_row
from llc.services.contact import ContactService
from llc.services.portability_import import PortabilityImportMixin
from llc.services.secret import SecretService
from llc.services.work_item_import import create_project

_COMPANY = uuid.UUID("11111111-1111-4111-8111-111111111111")


def _session(found=None):
    """An AsyncSession stand-in whose one query finds *found*."""
    result = MagicMock()
    result.scalar_one_or_none.return_value = found
    result.rowcount = 1
    return MagicMock(execute=AsyncMock(return_value=result), flush=AsyncMock(), refresh=AsyncMock())


def _added(session):
    return session.add.call_args.args[0]


def test_a_new_api_key_and_budget_row():
    record, _raw = _build_key("agent", str(_COMPANY), "name", None)

    assert record.id.version == 7
    assert _default_budget_row("agent", str(_COMPANY), Decimal("1")).id.version == 7


@pytest.mark.asyncio
async def test_a_new_contact():
    service = ContactService(activity_log=MagicMock(record=AsyncMock()))

    contact = await service.create(_session(), _COMPANY, "A Person")

    assert contact.id.version == 7


@pytest.mark.asyncio
async def test_a_new_ai_line():
    row = await record_approved_line(
        _session(),
        company_id=_COMPANY,
        key="send_email",
        line=MagicMock(value="ask"),
        approval_id=uuid.uuid4(),
        decided_by="user",
    )

    assert row.id.version == 7


@pytest.mark.asyncio
async def test_a_new_secret():
    service = SecretService(activity_log=MagicMock(record=AsyncMock()))

    with patch.object(service, "_fernet", return_value=MagicMock(encrypt=MagicMock(return_value=b"x"))):
        secret = await service.set(_session(), str(_COMPANY), "NAME", "value", "agent")

    assert secret.id.version == 7


@pytest.mark.asyncio
async def test_an_imported_project_and_goal():
    session = _session()
    assert (await create_project(session, {}, _COMPANY)).version == 7

    importer = PortabilityImportMixin()
    importer.session = _session()
    with patch.object(importer, "_goal_titles_exist", AsyncMock(return_value=[])):
        assert (await importer._import_goal({"title": "t"}, _COMPANY)).version == 7


@pytest.mark.asyncio
async def test_the_backfills_default_project():
    session = _session()
    plan = ({uuid.uuid4(): (None, False)}, set(), None)

    with patch.object(project_backfill, "_plan_for", AsyncMock(return_value=plan)):
        await project_backfill.apply_project_backfill(session, _COMPANY)

    assert _added(session).id.version == 7
