# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a new chat turn starts from: every ``ChatState`` field is reset here or kept for a stated reason (#23891).

The checkpointer carries the state of a chat from one turn to the next, and a new turn's input names only
``session_id``, ``user_message`` and ``context``. A field nothing resets keeps the last turn's value: ``error``
did, and every later turn then ended right after intent detection. ``turn_state_reset_23891_test.py`` fails when a
``ChatState`` field is in neither list.

A resume does not run ``initialize_session``, so none of this is applied to a paused turn that continues.
"""

from __future__ import annotations

from typing import Any, Dict

from chat_workflow.graph_parse_feedback import INITIAL_PARSE_STATE
from chat_workflow.graph_planner import NO_PLAN

#: Fields ``fresh_turn_state`` does not set, each with the reason.
KEPT_ACROSS_TURNS: Dict[str, str] = {
    "session_id": "input: every new turn supplies it",
    "user_message": "input: every new turn supplies it",
    "context": "input: every new turn supplies it",
    "terminal_session_id": "initialize_session sets it from this turn's session",
    "user_wants_exit": "initialize_session sets it from this turn's message",
    "turn_id": "initialize_session mints it for this turn",
    "turn_asker": "initialize_session records it from this turn's context",
    "iteration_context": "no node sets it",
}


def fresh_turn_state() -> Dict[str, Any]:
    """The per-turn fields at their starting values; new containers on every call."""
    return {
        "error": None,  # #23891: a failed turn must not end the ones after it
        # Intent detection
        "special_intent_handled": False,
        "intent_messages": [],
        # The model loop
        "llm_params": {},
        "llm_response": "",
        "iteration_count": 0,
        "all_llm_responses": [],
        "execution_history": [],
        "workflow_messages": [],
        "tool_calls": [],
        "should_continue": False,
        "consecutive_invalid_tool_calls": 0,  # #20848: "in a row" within one turn
        **INITIAL_PARSE_STATE,
        # Knowledge
        "used_knowledge": False,
        "rag_citations": [],
        "agentic_context": "",
        "agentic_search_queries": [],
        # Approval: a yes never outlives its turn (#18430), nor does a verifier reading (#21843)
        "approval_decision": None,
        "pending_approval": None,
        "approval_plan_id": "",
        "verifier_verdicts": {},
        # Reflection and judge (#1373, #10599): the judge retries once per turn, not once per chat
        "reflection_count": 0,
        "reflection_max": None,
        "reflection_history": [],
        "rlm_refinement_hint": "",
        "judge_count": 0,
        # Tool-call loop detection (#3254) and the stall question (#21022)
        "tool_call_fingerprints": [],
        "tool_loop_count": 0,
        "tool_loop_warning": "",
        "stall_question": None,
        **NO_PLAN,  # #21023: a plan never outlives its turn
    }
