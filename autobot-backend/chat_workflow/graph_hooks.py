# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Plugin lifecycle hooks the chat graph fires around LLM execution (moved out of ``graph.py``, #21023).

``graph.py`` is over the file-size ceiling and may not grow; these three were self-contained, so they live
here. ``graph`` imports the hooks it calls itself by name, so a test patches those on ``graph``.
``fail_model_pass`` is the one way a graph node ends a turn whose model call failed (#23730); it calls the error
hook, so a test patches that one here.
"""

from typing import Any, Dict, List, Tuple

from autobot_shared.logging_manager import get_logger
from chat_workflow.turn_control import final_error_message
from services.llm_default_route import ProviderTurnRefused, llm_failure_text

logger = get_logger(__name__)


async def _emit_planned_agent_error_hooks(session_id, iteration, exc: Exception) -> None:
    """Fire ON_AGENT_ERROR for the plan-only path (mirrors generate_response). GH#11202."""
    try:
        from autobot_shared.plugin_sdk import Hook, HookRegistry

        await HookRegistry().call_hook(
            Hook.ON_AGENT_ERROR.value,
            session_id=session_id,
            iteration=iteration,
            error=str(exc),
        )
    except Exception as _hook_exc:  # noqa: BLE001
        logger.warning("Plugin hook ON_AGENT_ERROR failed (non-fatal): %s", _hook_exc)


async def _emit_planned_agent_complete_hook(session_id, iteration, llm_response: str) -> None:
    """Fire ON_AGENT_COMPLETE for the plan-only path (mirrors generate_response). GH#11202."""
    try:
        from autobot_shared.plugin_sdk import Hook, HookRegistry

        await HookRegistry().call_hook(
            Hook.ON_AGENT_COMPLETE.value,
            session_id=session_id,
            iteration=iteration,
            response=llm_response or "",
        )
    except Exception as _hook_exc:  # noqa: BLE001
        logger.warning("Plugin hook ON_AGENT_COMPLETE failed (non-fatal): %s", _hook_exc)


async def _emit_agent_execute_hook(session_id, iteration) -> None:
    """Issue #3278: notify plugins before LLM execution."""
    try:
        from autobot_shared.plugin_sdk import Hook, HookRegistry

        await HookRegistry().call_hook(
            Hook.ON_AGENT_EXECUTE.value,
            session_id=session_id,
            iteration=iteration,
            agent_name="chat_workflow",  # the declared contract (HOOK_REGISTRY) (#20888)
        )
    except Exception as _hook_exc:  # noqa: BLE001
        logger.warning("Plugin hook ON_AGENT_EXECUTE failed (non-fatal): %s", _hook_exc)


async def fail_model_pass(
    exc: Exception, messages: List[Dict[str, Any]], stream_cb, step: Tuple[str, float], session_id, iteration: int
) -> Dict[str, Any]:
    """The state of a pass whose model call failed: the error is shown, and ``persist_conversation`` stores it.

    The state carries the shown text, not the exception's: a caller logs an exception that is not a refusal.
    """
    from chat_workflow.cot_events import emit_step_complete

    error_msg = final_error_message(llm_failure_text(exc))
    messages.append(error_msg)
    if stream_cb:
        await stream_cb(error_msg)
    emit_step_complete(step[0], step[1], output_summary=error_msg["content"], session_id=session_id)
    await _emit_planned_agent_error_hooks(session_id, iteration, exc)
    return {"error": error_msg["content"], "workflow_messages": messages}


async def refused_turn(refusal: ProviderTurnRefused, stream_cb) -> Dict[str, Any]:
    """The graph state of a turn refused before its model pass: its reason is the turn's error message."""
    message = final_error_message(str(refusal))
    if stream_cb:
        await stream_cb(message)
    return {"error": str(refusal), "workflow_messages": [message]}
