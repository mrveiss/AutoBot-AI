# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A company's pending list and count leave out an expired approval (#17043)."""

from datetime import timedelta

import pytest

from autobot_shared.time_utils import now_utc
from llc.services.approval import ApprovalService
from llc.tests.approval_enforcement_support_test import session_factory  # noqa: F401 -- fixture
from llc.tests.approval_enforcement_support_test import _ORG
from models.approval import Approval


@pytest.mark.asyncio
async def test_pending_list_and_count_leave_out_expired_rows(session_factory) -> None:  # noqa: F811
    day = timedelta(days=1)
    async with session_factory() as session:
        for title, expires_at in (("gone", now_utc() - day), ("due", now_utc() + day), ("open", None)):
            session.add(
                Approval(
                    title=title, approval_type="strategy", status="pending", company_id=_ORG, expires_at=expires_at
                )
            )
        await session.commit()
        service = ApprovalService()

        assert sorted(a.title for a in await service.get_pending(session, _ORG)) == ["due", "open"]
        assert await service.count_pending(session, _ORG) == 2
