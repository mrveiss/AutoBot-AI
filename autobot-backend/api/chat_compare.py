# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Multi-model comparison API endpoint (Issue #4414).

POST /api/chat/compare
  - Accepts {prompt, models, context?}
  - Fans out to N providers concurrently via asyncio.gather(return_exceptions=True)
  - Streams SSE — one stream per model interleaved on the same connection
  - One model erroring does NOT cancel others

SSE event shapes:
  {"model": "<provider>/<model>", "delta": "...", "done": false}
  {"model": "<provider>/<model>", "done": true}
  {"model": "<provider>/<model>", "error": "...", "done": true}
"""

import asyncio
import json
from contextlib import aclosing
from typing import AsyncGenerator, AsyncIterator, Dict, List

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from api.schemas_chat import CompareRequest
from auth_middleware import get_current_user
from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.llm_provider_names import ProviderRefused, raised_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import CategoryDefaults
from llm_shared.provider_degradation import AllCredentialsNeedReauthError
from llm_shared.provider_egress import switch_refusal
from llm_shared.types import LLMType
from services.llm_default_route import route_request
from services.llm_usage_recording import recorded_stream, spend_attribution

logger = get_logger(__name__)

router = APIRouter(tags=["chat"])

_COMPARE_ENDPOINT = "/api/chat/compare"

# ---------------------------------------------------------------------------
# Module-level singleton — initialized once, no lazy-init race (#5023)
# ---------------------------------------------------------------------------

_init_lock: asyncio.Lock = asyncio.Lock()
_compare_interface: object | None = None


async def _get_compare_interface() -> object:
    """Return the process-level LLMService singleton, initializing it once (#5023)."""
    global _compare_interface
    if _compare_interface is not None:
        return _compare_interface
    async with _init_lock:
        if _compare_interface is None:
            from services.llm_service import get_llm_service

            _compare_interface = get_llm_service()
    return _compare_interface


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_provider_model(spec: str) -> tuple[str, str]:
    """(provider, model) of a spec. The part before '/' is a provider only when it is a provider's name; else the
    whole spec is the model, as the pages send it (``name:tag``, ``hf.co/...``), and it names no provider."""
    from llm_shared import get_provider_registry
    from llm_shared.provider_ownership import names_a_provider

    head, _, model = spec.strip().partition("/")
    if names_a_provider(get_provider_registry(), head.strip()):
        return head.strip(), model.strip()
    return "", spec.strip()


def _split_unknown(specs: List[str], qualified: bool) -> tuple[List[str], List[str]]:
    """``(specs to ask, error events)``. From a caller that sends ``provider/model``, a spec whose provider is not
    one is refused here: read as a model's name it would go to the default provider (#23844)."""
    from llm_shared import get_provider_registry

    registry = get_provider_registry()
    asked, errors = [], []
    for spec in specs:
        head, slash, _ = spec.strip().partition("/")
        unnamed = qualified and slash and head.strip() and not _parse_provider_model(spec)[0]
        why = registry.refusal_for(head.strip()) if unnamed else None
        if why:
            reason = raised_refusal(ProviderRefused(why))  # streamed: no name the server does not know
            errors.append(_sse({"model": spec, "error": reason, "done": True}))
        else:
            asked.append(spec)
    return asked, errors


async def _after(events: List[str], stream: AsyncIterator[str]) -> AsyncIterator[str]:
    """*events*, then *stream*, which is closed with this one."""
    async with aclosing(stream):
        for event in events:
            yield event
        async for item in stream:
            yield item


def _build_compare_request(model_spec: str, messages: List[Dict], user_id: str | None):
    """The streaming chat request for one model of a comparison, with its spend attribution (#16924)."""
    from llm_shared.models import LLMRequest

    provider_name, model_name = _parse_provider_model(model_spec)
    return LLMRequest(
        messages=messages,
        llm_type=LLMType.CHAT,
        provider=provider_name or None,
        model_name=model_name or None,
        stream=True,
        metadata=spend_attribution(user_id=user_id, endpoint=_COMPARE_ENDPOINT),
    )


async def _resolve_provider(model_spec: str, llm_request):
    """Return ``(provider, None)``, or ``(None, error_sse)`` when the model cannot be served."""
    from llm_shared import get_provider_registry

    provider_name, _ = _parse_provider_model(model_spec)
    registry = get_provider_registry()
    if not provider_name:  # #23730: a spec naming no provider follows the switch
        registry, failure = await route_request(registry, llm_request, named_model=llm_request.model_name)
        if failure:
            return None, _sse({"model": model_spec, "error": failure, "done": True})
    try:
        provider = await registry.get_provider_for_request(
            provider_name=provider_name or None,
            request=llm_request,
        )
    except AllCredentialsNeedReauthError as exc:
        return None, _sse({"model": model_spec, "error": str(exc), "done": True})
    if provider is None:
        refusal = await switch_refusal(registry, provider_name or None, model_name=llm_request.model_name)
        error = refusal or f"No provider available for {model_spec!r}"
        return None, _sse({"model": model_spec, "error": error, "done": True})
    return provider, None


async def _stream_single_model(
    model_spec: str,
    messages: List[Dict],
    user_id: str | None = None,
) -> AsyncGenerator[str, None]:
    """
    Yield SSE data lines for a single model using real provider streaming (#5013).

    Resolves the provider via ProviderRegistry and streams through
    ``recorded_stream`` so chunks arrive as they are generated and each model's
    spend is recorded against ``user_id`` (#16924). It holds the provider itself
    rather than going through ``LLMService.stream()``: a comparison must answer
    from the model asked for, and that path falls back to other models.
    """
    try:
        llm_request = _build_compare_request(model_spec, messages, user_id)
        provider, error = await _resolve_provider(model_spec, llm_request)
        if error is not None:
            yield error
            return
        # #23255: closing this stream awaits the spend record before a cancellation completes
        async with aclosing(recorded_stream(provider, llm_request)) as stream:
            async for chunk in stream:
                if chunk:
                    yield _sse({"model": model_spec, "delta": chunk, "done": False})
        yield _sse({"model": model_spec, "done": True})
    except Exception as exc:
        logger.warning("compare stream error for %s: %s", model_spec, exc)
        # Issue #9410: Never leak exception details in SSE streams
        yield _sse({"model": model_spec, "error": "Model comparison failed", "done": True})


#: SSE events buffered between the model streams and the response; the streams block at the bound (#23256).
COMPARE_QUEUE_MAX = env_int_clamped("AUTOBOT_CHAT_COMPARE_QUEUE_MAX", 1000, 1, 1_000_000)


def _sse(payload: Dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


async def _drain_model(gen: AsyncGenerator[str, None], queue: BoundedEventQueue) -> None:
    """Move one model stream into the shared queue (blocking at the bound), then close it and send its sentinel."""
    try:
        async for item in gen:
            await queue.put(item)
    finally:
        try:
            await gen.aclose()  # #23255: finish the model stream (its spend record) before the join returns
        finally:
            queue.put_overbound(None)  # done sentinel: always sent, even if the generator raised or queue full


def _start_model_drains(
    model_specs: List[str], messages: List[Dict], user_id: str | None, queue: BoundedEventQueue
) -> List[asyncio.Task]:
    """Start one drain task per model, each feeding the shared queue."""
    return [
        asyncio.create_task(_drain_model(_stream_single_model(spec, messages, user_id), queue)) for spec in model_specs
    ]


async def _fan_out_stream(
    model_specs: List[str],
    messages: List[Dict],
    user_id: str | None = None,
) -> AsyncIterator[str]:
    """
    Interleave SSE events from all models concurrently using a bounded queue (content blocks the model stream; #23256).

    Each model gets its own async generator.  A coordinator task drains all
    generators round-robin via a shared asyncio.Queue so results are
    interleaved as they arrive rather than sequentially.
    """
    queue = BoundedEventQueue(COMPARE_QUEUE_MAX, name="chat compare queue")
    n_models = len(model_specs)
    sentinel_count = 0

    tasks = _start_model_drains(model_specs, messages, user_id, queue)  # all model streams run concurrently

    try:
        while sentinel_count < n_models:
            item = await queue.get()
            if item is None:
                sentinel_count += 1
            else:
                yield item
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)  # retrieve every task's outcome


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.post("/chat/compare", response_model=None)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="compare_models",
    error_code_prefix="CHAT_COMPARE",
)
async def compare_models(
    body: CompareRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
) -> StreamingResponse:
    """
    Fan out a prompt to multiple LLM providers/models and stream all responses
    concurrently as SSE (Issue #4414).

    Each SSE event is a JSON object:
      {"model": "provider/model", "delta": "text", "done": false}
      {"model": "provider/model", "done": true}
      {"model": "provider/model", "error": "message", "done": true}
    """
    from autobot_shared.principal import resolve_principal_id
    from chat_command_gate import commands_refused
    from llm_shared.run_credentials import stream_with_llm_principal
    from services.chat_budget_gate import enforce_chat_budget

    if refused := commands_refused(body.prompt, body.context):  # #24482: no model is asked
        events = [_sse({"model": model, "error": refused, "done": True}) for model in body.models]
        return StreamingResponse(iter(events), media_type="text/event-stream")

    # Ensure LLMInterface singleton is initialized (used for future non-registry paths).
    await _get_compare_interface()

    user_content = body.prompt
    if body.context:
        user_content = f"{body.context}\n\n{user_content}"

    messages = [{"role": CategoryDefaults.ROLE_USER, "content": user_content}]
    user_id = resolve_principal_id(current_user)
    # Before the SSE headers go out: a refusal is a 402, not a 200 stream of per-model errors (#16845).
    await enforce_chat_budget(user_id, str(current_user.get("org_id") or ""))

    asked, refused = _split_unknown(body.models, body.provider_qualified)
    return StreamingResponse(
        # #19241: each fanned-out call prefers this user's own signed-in provider token, for this response only.
        stream_with_llm_principal(
            (user_id or "", str(current_user.get("org_id") or "")),
            _after(refused, _fan_out_stream(asked, messages, user_id)),
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
