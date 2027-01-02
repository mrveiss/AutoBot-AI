# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What one pass of the chat loop adds to its request: thinking mode, reasoning effort (#8993, #9017), a screenshot.

Moved out of ``manager.py`` unchanged in behaviour, to make room under that file's size
ceiling for the failover seam (#19753): the module only ever shrinks.
"""

from __future__ import annotations

from typing import Any, Dict, List

from async_chat_workflow import WorkflowMessage
from autobot_shared.ai_lines import VERIFIED_USER_KEY
from autobot_shared.chat_model_context import chat_think_field, note_chat_turn_think, note_session_thinking
from autobot_shared.logging_manager import get_logger
from autobot_shared.message_content import image_part
from constants.threshold_constants import CategoryDefaults
from llm_shared.allowed_providers import only_external
from llm_shared.models import LLMRequest
from llm_shared.provider_egress import ImageAddressUnresolved, ImageInputRefused, assert_images_allowed
from llm_shared.providers.anthropic_request import thinking_request_kwargs
from llm_shared.providers.ollama_provider import OllamaProvider
from llm_shared.providers.reasoning_effort import map_effort_to_provider_params
from llm_shared.types import LLMType
from llm_shared.vision_capability import resolve_model_supports_thinking
from services.llm_fallback_chain import chosen_llm_provider

from .attachment_context import NOTICE_TYPE, persist_notices

logger = get_logger(__name__)

_SCREENSHOT_KEY = "base64_image"  # where a tool result keeps its screenshot
_SCREENSHOT_REFUSED_KEY = "screenshot_not_sent"  # on a tool result of this turn whose screenshot was taken out


async def _image_refusal(ctx: Any, image_b64: str) -> ImageInputRefused | None:
    """Why the provider layer's image rule keeps the image from the model this pass posts to; None when it may go."""
    provider = OllamaProvider(settings={"base_url": ctx.ollama_endpoint})
    message: Dict[str, Any] = {"role": CategoryDefaults.ROLE_USER, "content": [image_part(image_b64)]}
    try:
        with only_external(chosen_llm_provider()):
            await assert_images_allowed(provider, LLMRequest(messages=[message], model_name=ctx.selected_model))
    except ImageInputRefused as exc:
        logger.warning("No screenshot in the chat request: %s", exc)
        return exc
    return None


async def screenshot_for_model(ctx: Any, image_b64: str | None) -> tuple[str | None, List[WorkflowMessage]]:
    """``(the screenshot this pass may send, the notice that says why it sends none)``.

    The chat loop posts its own request, so it asks the provider layer's image rule here. A refused screenshot is
    taken out of the turn's tool results: no later pass sends it, and the person is told once per turn.
    """
    refusal = await _image_refusal(ctx, image_b64) if image_b64 else None
    if refusal is None:
        return image_b64, []
    told = any(_SCREENSHOT_REFUSED_KEY in step for step in ctx.execution_history)
    for step in ctx.execution_history:
        if step.pop(_SCREENSHOT_KEY, None):
            step[_SCREENSHOT_REFUSED_KEY] = True
    if told:
        return None, []
    code = "screenshot_unresolved" if isinstance(refusal, ImageAddressUnresolved) else "screenshot"
    notices = [WorkflowMessage(type=NOTICE_TYPE, content=refusal.args[0], metadata={"code": code})]
    await persist_notices(ctx.session_id, notices)
    return None, notices


def effort_context(requested: str | None, user_id: str | None) -> Dict[str, Any]:
    """The context ``resolve_reasoning_effort`` reads, for a route that already holds the authenticated *user_id*."""
    return {"reasoning_effort": requested, VERIFIED_USER_KEY: user_id}


async def resolve_reasoning_effort(context: Dict[str, Any]) -> str:
    """Resolve reasoning effort with priority: per-request > user-default > 'auto'.

    Resolution order (#9017):
      1. context["reasoning_effort"] — per-conversation value from the request
      2. Redis user:{id}:preferences:reasoning_effort — account-level default
      3. 'auto' — no extra params, provider decides

    Invalid or missing values are returned as 'auto' (inert).
    """
    effort: str | None = context.get("reasoning_effort")
    if effort:
        return effort

    user_id: str | None = context.get(VERIFIED_USER_KEY)  # #23892: never an id the request body named
    if user_id:
        try:
            from api.users import _get_user_preferences_from_redis

            prefs = await _get_user_preferences_from_redis(user_id)
            return prefs.reasoning_effort
        except Exception as exc:
            logger.warning("[#9017] Failed to load user reasoning_effort pref: %s", exc)

    return "auto"


def hosted_request_extras(effort: str | None, thinking_enabled: bool, budget_tokens: int) -> Dict[str, Any]:
    """``LLMService.chat`` kwargs carrying thinking (or, when it is off, reasoning effort) to a hosted provider.

    ``thinking_tokens`` is expanded by the provider into adaptive or fixed-budget thinking for its own model
    (``requires_adaptive_thinking``, #20884); a provider with no thinking support ignores it. Thinking wins over
    effort, as in :func:`_provider_reasoning_kwargs` (#20922, #9017).
    """
    if thinking_enabled:
        return {"metadata": {"api_kwargs": {"thinking_tokens": budget_tokens, "temperature": 1}}}
    if effort and effort != "auto":
        return {"metadata": {"api_kwargs": {"reasoning_effort": effort}}}
    return {}


def chat_turn_request_kwargs(effort: str | None, thinking_enabled: bool, budget_tokens: int) -> Dict[str, Any]:
    """The kwargs every user chat turn (``/api/chat``, ``/api/chat/stream``) passes to ``LLMService``.

    The CHAT tier, as the GUI workflow path uses (``llm_failover``), so ``AUTOBOT_LLM_TEMPERATURE`` and the CHAT
    max_tokens/top_p reach every chat route instead of the GENERAL fallback (#23428), plus the hosted extras.
    """
    return {"llm_type": LLMType.CHAT, **hosted_request_extras(effort, thinking_enabled, budget_tokens)}


def _thinking_kwargs(model: str, budget_tokens: int) -> Dict[str, Any]:
    """Anthropic thinking request kwargs for *model*: adaptive or fixed-budget, as the SSOT says (#20884)."""
    return {**thinking_request_kwargs(model, budget_tokens), "temperature": 1}


async def ollama_think_kwargs(model: str, endpoint: str, thinking_enabled: bool) -> Dict[str, bool]:
    """``{"think": bool}`` for a thinking-capable local model with a user-set toggle, else ``{}`` (#22258).

    The decision is ``chat_model_context.chat_think_field``; this only reads the model's capability from the runtime.
    Only on/off is sent: the runtime's ``/api/show`` lists a ``thinking`` capability and no budget or level for it, so
    there is no reported value to map the UI's budget onto (a level such as ``low`` would be guessed from a name).
    """
    if "claude" in model.lower():
        return {}
    return chat_think_field(thinking_enabled, await resolve_model_supports_thinking(model, endpoint))


async def build_reasoning_api_kwargs(
    context: Dict[str, Any], selected_model: str, ollama_endpoint: str = "", session_id: str = ""
) -> Dict[str, Any] | None:
    """The provider kwargs of :func:`_provider_reasoning_kwargs` plus Ollama's top-level ``think`` (#22258)."""
    toggle = bool(context.get("thinking_mode_enabled", False))  # unset = off, as the GUI shows (#22258)
    note_session_thinking(session_id, toggle)  # the interpretation pass of this session carries no context
    think = await ollama_think_kwargs(selected_model, ollama_endpoint, toggle) if ollama_endpoint else {}
    note_chat_turn_think(think)  # this turn's field, `{}` with no endpoint: never the previous turn's (#22258)
    kwargs = await _provider_reasoning_kwargs(context, selected_model)
    return {**(kwargs or {}), **think} or None


async def _provider_reasoning_kwargs(context: Dict[str, Any], selected_model: str) -> Dict[str, Any] | None:
    """Thinking-mode (#8993) or reasoning-effort (#9017) kwargs for this iteration, else ``None``.

    Effort is applied only when thinking mode is not already set (avoid double-config); a
    per-conversation override beats the user default, and 'auto' adds nothing.
    """
    is_claude = "claude" in selected_model.lower()
    if context.get("thinking_mode_enabled") and is_claude:
        budget_tokens = int(context.get("thinking_budget_tokens", 10000))
        logger.info("[#8993] Thinking mode enabled for model=%s budget_tokens=%d", selected_model, budget_tokens)
        return _thinking_kwargs(selected_model, budget_tokens)

    effort = await resolve_reasoning_effort(context)
    if not effort or effort == "auto":
        return None
    effort_params = map_effort_to_provider_params(effort, selected_model)
    if not effort_params:
        return None
    logger.info(
        "[#9017] Reasoning effort=%s applied for model=%s params=%s", effort, selected_model, list(effort_params)
    )
    thinking_tokens = effort_params.get("thinking_tokens")
    if thinking_tokens and is_claude:
        return _thinking_kwargs(selected_model, thinking_tokens)
    return effort_params
