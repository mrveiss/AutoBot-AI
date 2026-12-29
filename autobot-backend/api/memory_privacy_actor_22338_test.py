# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every audited memory-privacy action names the caller's principal id, never the username (#22338)."""

from contextlib import nullcontext
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api import memory_privacy as mp
from memory.transparency import AmbiguousMemoryId

_USER = {"user_id": "u-123", "username": "alice"}
#: The route only hands the request to the admin check, which an own-data call never reaches.
_OWN = {"request": object(), "target_user_id": None, "current_user": _USER}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "args", "dependency", "fake", "action"),
    [
        (mp.list_memories, {}, "memory.transparency.list_user_memories", AsyncMock(return_value=[]), "list"),
        (
            mp.forget_everywhere,
            {"memory_id": "6"},
            "memory.transparency.forget_everywhere",
            AsyncMock(return_value={"graph": True}),
            "forget_everywhere",
        ),
        (
            mp.forget_everywhere,
            {"memory_id": "6"},
            "memory.transparency.forget_everywhere",
            AsyncMock(side_effect=AmbiguousMemoryId("6", ["general", "graph"])),
            "forget_everywhere",
        ),
        (
            mp.forget_from_store,
            {"store": "graph", "memory_id": "6"},
            "memory.transparency.forget_memory",
            AsyncMock(return_value=True),
            "forget",
        ),
        (
            mp.amend_memory,
            {"store": "verbatim", "memory_id": "6", "body": mp.AmendRequest(content="x")},
            "api.memory_privacy._amend_verbatim",
            AsyncMock(return_value=True),
            "amend",
        ),
        (mp.export_memory, {}, "memory.transparency.export_user_memory", AsyncMock(return_value={}), "export"),
    ],
)
async def test_the_audited_actor_is_the_principal_id(route, args, dependency, fake, action):
    with patch(dependency, fake), patch("api.memory_privacy.audit_log", AsyncMock()) as audit:
        with pytest.raises(HTTPException) if fake.side_effect else nullcontext() as refusal:
            await route(**args, **_OWN)

    if fake.side_effect:
        assert refusal.value.status_code == 409  # the ambiguous id: refused, and still audited
    assert audit.await_args.args[0] == f"memory.privacy.{action}"
    assert audit.await_args.kwargs["user_id"] == "u-123"
