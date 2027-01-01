# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Parse-failure feedback for the chat graph itself (#21843).

A reply whose TOOL_CALL did not parse ran nothing. The graph tells the model so and asks again, bounded by
``limits.INVALID_CALL_LIMIT``, whether or not RLM reflection is on. When the budget is spent the user gets
``NO_ANSWER_FALLBACK``, never the markup and never an empty reply. Intermediate replies are stored cleaned, so
raw markup is never persisted; the failure stays recorded as a ``tool_call_parse`` step in ``execution_history``.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping

import chat_workflow.limits as limits
from chat_workflow.persisted_metadata import TURN_FINAL_KEY
from chat_workflow.reflection_gate import NO_ANSWER_FALLBACK
from chat_workflow.tool_call_args import clean_reply_text, is_deferred_plan, lacks_answer, parse_failure_step

#: ``ChatState`` keys this module owns; reset at the start of a turn.
INITIAL_PARSE_STATE: Dict[str, Any] = {"parse_retries": 0, "parse_retry_pending": False}


async def _fallback(state: Mapping[str, Any], update: Dict[str, Any], stream_cb) -> Dict[str, Any]:
    message = {
        "type": "response",
        "content": NO_ANSWER_FALLBACK,
        "metadata": {"parse_fallback": True, TURN_FINAL_KEY: True},
    }
    if stream_cb:
        await stream_cb(message)
    responses = [*update["all_llm_responses"][:-1], ""]
    return {
        **update,
        "workflow_messages": [*update["workflow_messages"], message],
        "all_llm_responses": responses,
        "llm_response": "",
        "parse_retry_pending": False,
    }


async def apply_parse_feedback(
    state: Mapping[str, Any], update: Dict[str, Any], stream_cb=None, *, answered: bool = True
) -> Dict[str, Any]:
    """*update* (one generation's state update) with the parse failure fed back, or the fallback once spent.

    The only place a graph generation adds the fallback: the plan pass it follows emits none (#23296).

    *answered* is False when the pass got no response at all (a budget refusal, a provider error): the real error is
    already shown, so nothing is added, as on the manager path.
    """
    iteration = update.get("iteration_count", 0)
    response = update.get("llm_response", "")
    # A deferred plan-first reply is left alone: its plan is shown and stored as generated (#716).
    settled = bool(update.get("tool_calls") or update.get("error")) or is_deferred_plan(response, iteration)
    settled = settled or not answered
    step = None if settled else parse_failure_step(response, iteration)
    if step is None:
        if not settled and lacks_answer(response, iteration):
            return await _fallback(state, update, stream_cb)  # #23296: no answer to show, whatever the evaluator says
        return {**update, "parse_retry_pending": False}
    retries = state.get("parse_retries", 0)
    if retries >= limits.INVALID_CALL_LIMIT or iteration >= limits.MAX_CONTINUATION_ITERATIONS:
        return await _fallback(state, update, stream_cb)
    responses = [*update["all_llm_responses"][:-1], clean_reply_text(update["llm_response"])]
    history = [*(update.get("execution_history") or state.get("execution_history") or []), step]
    return {
        **update,
        "all_llm_responses": responses,
        "execution_history": history,
        "parse_retries": retries + 1,
        "parse_retry_pending": True,
    }
