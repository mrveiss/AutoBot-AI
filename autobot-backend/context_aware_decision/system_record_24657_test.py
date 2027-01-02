# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A decision is written to the task store and read back (#24657).

The store is a real ``MemoryManager`` on a temporary database: the defect was a record that
``json.dumps`` could not write, which a stand-in for the store accepts.
"""

from datetime import datetime, timezone

from context_aware_decision.models import Decision, DecisionContext
from context_aware_decision.system import ContextAwareDecisionSystem
from context_aware_decision.types import DecisionConfidenceLevel, DecisionType
from memory import MemoryManager

SEEN_AT = datetime(2027, 1, 2, tzinfo=timezone.utc)


def _decision() -> Decision:
    return Decision(
        decision_id="dec-24657",
        decision_type=DecisionType.AUTOMATION_ACTION,
        chosen_action={"action": "noop", "seen_at": SEEN_AT},
        alternative_actions=[],
        confidence=0.9,
        confidence_level=DecisionConfidenceLevel.VERY_HIGH,
        reasoning="test",
        supporting_evidence=[],
        risk_assessment={},
        expected_outcomes=[],
        monitoring_criteria=[],
        fallback_plan=None,
        requires_approval=False,
        timestamp=0.0,
    )


def _context() -> DecisionContext:
    return DecisionContext(
        decision_id="dec-24657",
        decision_type=DecisionType.AUTOMATION_ACTION,
        primary_goal="test goal",
        context_elements=[],
        constraints=[],
        available_actions=[],
        risk_factors=[],
        user_preferences={},
        system_state={},
        historical_patterns=[],
        timestamp=0.0,
    )


async def test_a_decision_is_read_back_with_its_type_and_confidence(tmp_path):
    memory_manager = MemoryManager(db_path=str(tmp_path / "memory.db"))
    system = ContextAwareDecisionSystem(memory_manager=memory_manager)

    await system._store_decision_in_memory(_decision(), _context())

    records = await memory_manager.get_task_history(agent_type="context_aware_decision_system")
    assert len(records) == 1, "the decision was not recorded"
    stored = records[0].metadata["decision_data"]
    assert (stored["decision_type"], stored["confidence_level"]) == ("automation_action", "very_high")
    assert (stored["confidence"], stored["timestamp"]) == (0.9, "1970-01-01T00:00:00+00:00")
    assert records[0].outputs["confidence"] == 0.9
    assert records[0].outputs["chosen_action"]["seen_at"] == str(SEEN_AT)
