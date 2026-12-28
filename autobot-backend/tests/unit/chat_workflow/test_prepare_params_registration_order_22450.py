# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22450: the user message is registered before the lightweight-mode await; metadata is stamped after it."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_user_message_registered_before_configuration_await():
    try:
        from chat_workflow.manager import ChatWorkflowManager
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"chat_workflow not importable here: {exc}")

    events: list[str] = []
    session = MagicMock(session_id="s1", metadata={}, conversation_history=[])
    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    manager._register_user_message_in_history = MagicMock(side_effect=lambda *_: events.append("register"))
    manager._prepare_llm_request_params = AsyncMock(
        side_effect=lambda *a, **k: events.append("prompt") or {"prompt": "p", "model": "m"}
    )
    manager._fire_pre_compact_hook = AsyncMock()

    async def _decide(_msgs):
        events.append("await_start")
        assert "model_override" not in session.metadata  # metadata is written only after the await
        return False

    with (
        patch("chat_workflow.manager.decide_lightweight_mode", _decide),
        patch("chat_workflow.manager.apply_attachments", AsyncMock()),
    ):
        await manager._prepare_llm_workflow_params(session, "hi", {"model": "x"})

    assert events[:2] == ["register", "await_start"]
    assert events.index("prompt") > events.index("await_start")
    assert session.metadata["model_override"] == "x"
