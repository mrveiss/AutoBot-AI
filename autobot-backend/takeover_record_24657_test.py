# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A takeover session completes and its record is read back (#24657).

The store is a real ``MemoryManager`` on a temporary database. The takeover manager keeps its
sessions in process (its own fallback), so no Redis server takes part.
"""

from memory import MemoryManager
from takeover_manager import TakeoverManager, TakeoverTrigger


async def test_a_completed_takeover_is_read_back_with_its_request(tmp_path):
    memory_manager = MemoryManager(db_path=str(tmp_path / "memory.db"))
    manager = TakeoverManager(memory_manager=memory_manager)
    manager._redis_available = False

    request_id = await manager.request_takeover(
        trigger=TakeoverTrigger.MANUAL_REQUEST, reason="record test", requesting_agent="test_agent"
    )
    session_id = await manager.approve_takeover(request_id=request_id, human_operator="test_operator")
    assert await manager.complete_takeover_session(session_id=session_id, resolution="done")

    records = await memory_manager.get_task_history(agent_type="takeover_manager")
    completions = [r for r in records if r.task_name == "Takeover Session Completion"]
    assert len(completions) == 1, "the completion was not recorded"
    original = completions[0].metadata["original_request"]
    assert (original["request_id"], original["trigger"]) == (request_id, "manual_request")
