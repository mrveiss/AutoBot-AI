# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18147: a factory that returns None does not overwrite the recorded knowledge base, or start the import."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from initialization import lifespan


@pytest.mark.asyncio
@pytest.mark.parametrize(("returned", "recorded"), [(None, "live"), ("new", "new")], ids=["none", "instance"])
async def test_app_state_records_only_a_real_instance(returned, recorded) -> None:
    app = SimpleNamespace(state=SimpleNamespace())
    with (
        patch.object(lifespan, "get_or_create_knowledge_base", AsyncMock(return_value=returned)),
        patch.object(lifespan, "start_system_knowledge_import") as importing,
        patch.dict(lifespan.app_state, {"knowledge_base": "live"}),
        patch("autobot_shared.redis_client.get_redis_client"),
        patch("knowledge.tiering.get_tier_manager") as tier_manager,
    ):
        tier_manager.return_value.start = AsyncMock()
        await lifespan._init_knowledge_base(app)
        assert lifespan.app_state["knowledge_base"] == recorded
        assert importing.called is (returned is not None)
