# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The capped turn's last LLM pass: one answer from the results, never a tool call (#19715, #20720).

The pass dispatches nothing, but a model that ignores ``FINAL_ANSWER_INSTRUCTION`` still writes a TOOL_CALL. Its
output is therefore held until it is known to be clean: the user is shown, and the transcript stores, the reply
with every tool-call block removed, or ``NO_ANSWER_FALLBACK`` when none remains. The pass fires the same hooks and
``agent.step.*`` events as a normal pass (``generate_response``), so audit logs and the reasoning trace see it.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

import aiohttp

from autobot_shared.logging_manager import get_logger
from chat_workflow.persisted_metadata import TURN_FINAL_KEY
from chat_workflow.reflection_gate import NO_ANSWER_FALLBACK
from chat_workflow.reply_persistence import reply_prose_text
from chat_workflow.stream_identity import is_stream_marker
from chat_workflow.tool_call_args import lacks_answer
from chat_workflow.tool_call_loop import FINAL_ANSWER_INSTRUCTION
from services.llm_default_route import ProviderTurnRefused

logger = get_logger(__name__)


def settle_final_reply(
    new_messages: List[Dict[str, Any]], llm_response: str | None
) -> Tuple[List[Dict[str, Any]], str]:
    """The pass's messages and reply with tool-call markup removed; a reply message left empty is dropped."""
    kept: List[Dict[str, Any]] = []
    for message in new_messages:
        if message.get("type") == "response":
            content = reply_prose_text(message.get("content"))
            if not content:
                continue
            message = {**message, "content": content}
        kept.append(message)
    return kept, reply_prose_text(llm_response)


def _with_fallback(
    kept: List[Dict[str, Any]], reply: str, llm_response: str | None, iteration: int
) -> Tuple[List[Dict[str, Any]], str]:
    """The pass's messages and reply, with ``NO_ANSWER_FALLBACK`` when it holds no answer (#23296); this pass owns it.

    Decided on the raw *llm_response*: the call stripped from *reply* is what closes a block left open before it.
    With no answer, what is left of the reply is dropped, as on the graph path (``graph_parse_feedback``). An error
    the pass produced (a budget refusal, a provider error) is what the user is shown, so nothing is added to it.
    """
    if reply and not lacks_answer(llm_response or "", iteration):
        return kept, reply
    kept = [message for message in kept if message.get("type") != "response"]
    if any(message.get("type") == "error" for message in kept):
        return kept, ""
    metadata = {"parse_fallback": True, "iteration": iteration, TURN_FINAL_KEY: True}
    fallback = {"type": "response", "content": NO_ANSWER_FALLBACK, "metadata": metadata}
    return [*kept, fallback], ""


async def _run_held(state, config, iteration: int):
    """Run the pass with its stream held back; returns ``(messages_before, messages, llm_response, step)``.

    A switch refusal returns the node's state instead: the turn's error, with its reason (#23730).
    """
    from chat_workflow import graph
    from chat_workflow.cot_events import emit_step_start
    from chat_workflow.graph_hooks import _emit_agent_execute_hook, fail_model_pass

    manager = config["configurable"]["manager"]
    session_id = state.get("session_id")
    step = f"llm_iteration_{iteration}"
    start = emit_step_start(step, session_id=session_id, agent_type="chat_workflow", step_id=step)
    await _emit_agent_execute_hook(session_id, iteration)
    messages = list(state.get("workflow_messages", []))
    before = len(messages)
    ctx = graph._build_llm_iteration_context(state)
    graph._carry_tool_results_into_prompt(manager, ctx, state)
    ctx.initial_prompt = graph._inject_mid_conversation_warning(FINAL_ANSWER_INSTRUCTION, ctx.initial_prompt)
    try:
        messages, llm_response, _calls, _stop = await graph._run_llm_iteration_plan(
            manager, ctx, iteration, messages, None
        )
    except aiohttp.ClientError as exc:
        logger.error("Final answer call failed: %s", exc)
        from chat_workflow.graph_hooks import _emit_planned_agent_error_hooks

        await _emit_planned_agent_error_hooks(session_id, iteration, exc)
        llm_response = None
    except ProviderTurnRefused as exc:
        stream_cb = config["configurable"].get("stream_callback")
        return await fail_model_pass(exc, messages, stream_cb, (step, start), session_id, iteration)
    return before, messages, llm_response, (step, start)


async def run_final_pass(state, config) -> dict:
    """The body of the graph's ``force_final_answer`` node."""
    from chat_workflow.cot_events import emit_step_complete
    from chat_workflow.graph_hooks import _emit_planned_agent_complete_hook

    stream_cb = config["configurable"].get("stream_callback")
    iteration = state.get("iteration_count", 0) + 1
    held = await _run_held(state, config, iteration)
    if isinstance(held, dict):
        return held
    before, messages, llm_response, (step, started) = held
    kept, reply = settle_final_reply(messages[before:], llm_response)
    kept, reply = _with_fallback(kept, reply, llm_response, iteration)
    messages = [*messages[:before], *kept]
    for message in kept:
        if stream_cb and not is_stream_marker(message):  # #23204: the id marker is stored, never streamed
            await stream_cb(message)
    session_id = state.get("session_id")
    await _emit_planned_agent_complete_hook(session_id, iteration, reply)
    emit_step_complete(
        step, started, output_summary="final answer" if reply else "no final answer", session_id=session_id
    )
    return {
        "workflow_messages": messages,
        "all_llm_responses": [*state.get("all_llm_responses", []), reply],
        "iteration_count": iteration,
        "should_continue": False,
    }
