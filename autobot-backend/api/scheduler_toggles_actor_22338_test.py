# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The scheduler-toggle routes audit the admin's principal id, never the mutable username (#22338)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api import scheduler_toggles
from api.schemas_system import SchedulerToggleUpdate

_ADMIN = {"username": "root", "sub": "u-root"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "writer", "args"),
    [
        (scheduler_toggles.set_scheduler, "set_scheduler_enabled", (SchedulerToggleUpdate(enabled=True),)),
        (scheduler_toggles.clear_scheduler, "clear_scheduler_override", ()),
    ],
)
async def test_the_audited_actor_is_the_principal_id(route, writer, args):
    with (
        patch.object(scheduler_toggles, "_require_registered"),
        patch.object(scheduler_toggles, writer, new=AsyncMock(return_value=True)),
        patch.object(scheduler_toggles, "get_job", return_value=MagicMock(default_enabled=True)),
        patch.object(scheduler_toggles, "audit_log", new_callable=AsyncMock) as audit,
    ):
        await route("job", *args, _ADMIN)

    assert audit.await_args.kwargs["user_id"] == "u-root"
