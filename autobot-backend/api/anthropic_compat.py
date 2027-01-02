# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Anthropic-compatible API endpoint (#6591).

Exposes:
  POST /v1/messages  — accepts Anthropic Messages-format requests, delegates to
                       ProviderRegistry, returns Anthropic-format responses

Auth: Bearer token in Authorization header, validated via AutoBot's own JWT
middleware or virtual sk-... API keys.  Same auth + rate limit middleware as
openai_compat.py.
"""

from __future__ import annotations

import inspect
import json
from typing import Any, AsyncIterator, Dict, Iterator, List, Optional
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from api.compat_stream import (
    ANTHROPIC_ERROR_EVENT,
    failed_usage_fields,
    record_quietly,
    streamed_finish_reason,
    text_until_failure,
)
from api.openai_compat import (
    _AUTO_MODEL_NAMES,
    _enforce_virtual_key,
    _estimate_tokens,
    _oai_limiter,
    _remote_addr,
    _resolve_auth,
    _resolve_auto_model,
    _select_provider_or_503,
)
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from chat_command_gate import guard_client_turns
from llm_shared import get_provider_registry
from llm_shared.model_fallback_coordinator import get_fallback_coordinator
from llm_shared.models import INCOMPLETE_FINISH_REASON, LLMRequest
from llm_shared.run_credentials import get_llm_principal, llm_principal_scope_for, stream_with_llm_principal
from services.chat_budget_gate import enforce_chat_budget
from services.llm_api_key_service import LLMApiKeyRecord, get_llm_api_key_service
from services.llm_cost_tracker import get_cost_tracker
from services.llm_default_route import route_request
from services.llm_usage_recording import (
    ESTIMATED_TOKENS,
    MEASURED_TOKENS,
    record_response_usage,
    record_token_usage,
)

logger = get_logger(__name__)

router = APIRouter(tags=["anthropic-compat"])

# ---------------------------------------------------------------------------
# Anthropic Messages API request/response schemas
# ---------------------------------------------------------------------------


class AnthropicContentBlock(BaseModel):
    type: str = "text"
    text: str = ""


class AnthropicMessage(BaseModel):
    role: str
    # Anthropic supports both plain string and list-of-blocks for content
    content: str | List[AnthropicContentBlock]


class AnthropicRequest(BaseModel):
    model: str = "autobot-default"
    messages: List[AnthropicMessage]
    system: Optional[str] = None
    max_tokens: int = 1024
    temperature: Optional[float] = None
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    stop_sequences: Optional[List[str]] = None
    stream: bool = False
    metadata: Optional[Dict[str, Any]] = None


class AnthropicUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class AnthropicTextBlock(BaseModel):
    type: str = "text"
    text: str


class AnthropicResponse(BaseModel):
    id: str
    type: str = "message"
    role: str = "assistant"
    content: List[AnthropicTextBlock]
    model: str
    stop_reason: str = "end_turn"
    stop_sequence: Optional[str] = None
    usage: AnthropicUsage


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _make_message_id() -> str:
    return f"msg_{uuid4().hex[:24]}"


def _extract_content_text(content: str | List[AnthropicContentBlock]) -> str:
    """Flatten Anthropic content to plain text."""
    if isinstance(content, str):
        return content
    return "".join(block.text for block in content if block.type == "text")


def _map_finish_reason(finish_reason: str | None) -> str:
    """Map provider finish_reason to Anthropic stop_reason vocabulary."""
    if finish_reason in ("length", "max_tokens", INCOMPLETE_FINISH_REASON):
        return "max_tokens"
    if finish_reason in ("tool_calls", "tool_use"):
        return "tool_use"
    return "end_turn"


def _build_llm_request(body: AnthropicRequest, resolved_model: str | None = None) -> LLMRequest:
    """Convert Anthropic Messages-format request to AutoBot LLMRequest."""
    messages: List[Dict[str, str]] = []
    if body.system:
        messages.append({"role": "system", "content": body.system})
    for m in body.messages:
        messages.append({"role": m.role, "content": _extract_content_text(m.content)})
    effective_model = resolved_model or (body.model if body.model != "autobot-default" else None)
    return LLMRequest(
        messages=messages,
        model_name=effective_model,
        temperature=body.temperature if body.temperature is not None else config.llm_temperature,
        max_tokens=body.max_tokens,
        max_tokens_explicit="max_tokens" in body.model_fields_set,  # sent by the client, not the 1024 default (#23416)
        top_p=body.top_p if body.top_p is not None else 1.0,
        stop=body.stop_sequences,
        stream=body.stream,
        usage_sink={},  # a streamed answer's finish reason comes back here (#24603)
    )


async def _record_streamed_usage(
    provider,
    model_name: str,
    api_key_record: LLMApiKeyRecord | None,
    prompt_tokens: int,
    completion_tokens: int,
    cost_usd: float,
    outcome: Dict[str, Any],
) -> None:
    """Record the spend and the usage of one streamed answer (helper for _stream_generator_anthropic)."""
    if api_key_record is not None:
        svc = get_llm_api_key_service()
        await svc.record_spend(api_key_record, cost_usd)
        await svc.publish_usage_event(api_key_record, model_name, prompt_tokens, completion_tokens, cost_usd)
    # #16845: the per-key stream above is telemetry keyed by API key; budget policy
    # reads LLMUsageRecords, and nothing on this path was writing one. Recorded
    # unconditionally -- gateway traffic without an API key record still spends.
    await record_token_usage(
        provider=getattr(provider, "provider_name", "") or "",
        model=model_name,
        input_tokens=prompt_tokens,
        output_tokens=completion_tokens,
        endpoint="/v1/messages",
        metadata=dict(ESTIMATED_TOKENS),
        **outcome,
    )


def _sse(event_type: str, data: dict) -> str:
    """One server-sent event in the Anthropic wire format."""
    return f"event: {event_type}\ndata: {json.dumps(data)}\n\n"


def _opening_events(message_id: str, model_name: str, prompt_tokens: int, content_index: int) -> Iterator[str]:
    """Yield the events that come before the first text (helper for _stream_generator_anthropic)."""
    # message_start
    yield _sse(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": message_id,
                "type": "message",
                "role": "assistant",
                "content": [],
                "model": model_name,
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": prompt_tokens, "output_tokens": 0},
            },
        },
    )

    # content_block_start
    yield _sse(
        "content_block_start",
        {
            "type": "content_block_start",
            "index": content_index,
            "content_block": {"type": "text", "text": ""},
        },
    )

    # ping — Anthropic sends these periodically; one is enough for clients
    yield _sse("ping", {"type": "ping"})


async def _stream_generator_anthropic(
    provider,
    llm_request: LLMRequest,
    message_id: str,
    model_name: str,
    *,
    prompt_text: str = "",
    api_key_record: LLMApiKeyRecord | None = None,
) -> AsyncIterator[str]:
    """Yield Anthropic SSE events for a streaming completion."""
    completion_text_parts: List[str] = []
    content_index = 0

    prompt_tokens = _estimate_tokens(prompt_text)

    for event in _opening_events(message_id, model_name, prompt_tokens, content_index):
        yield event

    failures: List[Exception] = []
    async for text_chunk in text_until_failure(provider.stream_completion(llm_request), failures):
        completion_text_parts.append(text_chunk)
        yield _sse(
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": content_index,
                "delta": {"type": "text_delta", "text": text_chunk},
            },
        )

    if not failures:
        yield _sse("content_block_stop", {"type": "content_block_stop", "index": content_index})

    completion_text = "".join(completion_text_parts)
    completion_tokens = _estimate_tokens(completion_text)
    tracker = get_cost_tracker()
    cost_usd = tracker.calculate_cost(model_name, prompt_tokens, completion_tokens)

    async def record() -> None:
        outcome = failed_usage_fields(failures)
        await _record_streamed_usage(
            provider, model_name, api_key_record, prompt_tokens, completion_tokens, cost_usd, outcome
        )

    if failures:
        if completion_text_parts:  # before the error, on which clients hang up; no text is no spend
            await record_quietly(record())
        yield ANTHROPIC_ERROR_EVENT
        return

    # message_delta — carries final stop_reason + output token count
    yield _sse(
        "message_delta",
        {
            "type": "message_delta",
            "delta": {"stop_reason": _map_finish_reason(streamed_finish_reason(llm_request)), "stop_sequence": None},
            "usage": {"output_tokens": completion_tokens},
        },
    )
    yield _sse("message_stop", {"type": "message_stop"})
    await record()


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


async def _message_json_response(
    llm_response, *, message_id: str, resolved_model: str, requested_model: str, api_key_record
) -> JSONResponse:
    """Build the non-streaming Anthropic Messages reply: usage, cost header, per-key spend."""
    tokens = llm_response.usage or {}
    prompt_tokens = tokens.get("prompt_tokens", 0)
    completion_tokens = tokens.get("completion_tokens", 0)

    tracker = get_cost_tracker()
    cost_usd = tracker.calculate_cost(resolved_model, prompt_tokens, completion_tokens)

    response = AnthropicResponse(
        id=message_id,
        content=[AnthropicTextBlock(text=llm_response.content or "")],
        model=resolved_model,
        stop_reason=_map_finish_reason(llm_response.finish_reason),
        usage=AnthropicUsage(input_tokens=prompt_tokens, output_tokens=completion_tokens),
    )

    headers: Dict[str, str] = {}
    if cost_usd > 0:
        headers["x-llm-cost"] = str(cost_usd)
    if requested_model in _AUTO_MODEL_NAMES:
        headers["x-llm-routed-from"] = requested_model

    if api_key_record is not None:
        svc = get_llm_api_key_service()
        await svc.record_spend(api_key_record, cost_usd)
        await svc.publish_usage_event(api_key_record, resolved_model, prompt_tokens, completion_tokens, cost_usd)

    # #16845: priced under resolved_model, so the record must name it too.
    await record_response_usage(
        llm_response,
        endpoint="/v1/messages",
        model=resolved_model,
        metadata=dict(MEASURED_TOKENS),
    )

    return JSONResponse(content=response.model_dump(exclude_none=True), headers=headers)


@router.post("/messages", response_model=None)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="messages",
    error_code_prefix="ANTHROPIC_COMPAT",
)
async def messages(
    body: AnthropicRequest,
    request: Request,
) -> Any:
    """Anthropic-compatible messages endpoint (#6591).

    Accepts Bearer token auth (platform JWT or virtual sk-... key), delegates
    to ProviderRegistry, returns Anthropic Messages-format response.
    Virtual keys enforce per-key monthly budget and model whitelist.
    """
    _user, api_key_record = await _resolve_auth(request)
    await _oai_limiter.check_or_429(_remote_addr(request))
    await _enforce_virtual_key(api_key_record, body.model)  # model whitelist + budget (#6590)
    # #19241: a JWT user's own signed-in provider token first; a team sk- key names no user (system, then API key).
    with llm_principal_scope_for(_user):
        return await _handle_messages(body, api_key_record)


async def _handle_messages(body: AnthropicRequest, api_key_record: LLMApiKeyRecord | None) -> Any:
    """Route, call and format one Messages request, under the caller's LLM principal (#19241)."""
    guard_client_turns(body.messages)  # #24482
    await enforce_chat_budget()  # 402 when the user's or tenant's budget is exhausted (#16845)
    # Resolve auto-* model aliases via tiered routing
    if body.model in _AUTO_MODEL_NAMES:
        messages_raw: List[Dict[str, str]] = []
        if body.system:
            messages_raw.append({"role": "system", "content": body.system})
        messages_raw += [{"role": m.role, "content": _extract_content_text(m.content)} for m in body.messages]
        resolved_model = await _resolve_auto_model(body.model, messages_raw)
    elif body.model == "autobot-default":
        resolved_model = None
    else:
        resolved_model = body.model

    llm_request = _build_llm_request(body, resolved_model=resolved_model)
    named = None if body.model == "autobot-default" or body.model in _AUTO_MODEL_NAMES else body.model
    registry, failure = await route_request(get_provider_registry(), llm_request, named_model=named)  # #23730
    if failure:
        raise HTTPException(status_code=503, detail=failure)

    provider = await _select_provider_or_503(registry, llm_request)

    if not inspect.isasyncgenfunction(provider.stream_completion):
        raise ValueError(f"Provider {provider.provider_name!r} stream_completion must be an async generator function")

    message_id = _make_message_id()
    resolved_model = llm_request.model_name or provider.provider_name

    if body.stream:
        prompt_text = (body.system or "") + "\n" + "\n".join(_extract_content_text(m.content) for m in body.messages)
        stream_headers: Dict[str, str] = {
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
        if body.model in _AUTO_MODEL_NAMES:
            stream_headers["x-llm-routed-from"] = body.model
        return StreamingResponse(
            stream_with_llm_principal(  # #19241: the body streams after the endpoint's principal scope has ended
                get_llm_principal(),
                _stream_generator_anthropic(
                    provider,
                    llm_request,
                    message_id,
                    resolved_model,
                    prompt_text=prompt_text,
                    api_key_record=api_key_record,
                ),
            ),
            media_type="text/event-stream",
            headers=stream_headers,
        )

    # Non-streaming path — use fallback coordinator for quota-triggered model switch
    llm_response = await get_fallback_coordinator().execute_with_fallback(llm_request, registry)
    if llm_response.error:
        raise HTTPException(status_code=502, detail=llm_response.error)

    return await _message_json_response(
        llm_response,
        message_id=message_id,
        resolved_model=resolved_model,
        requested_model=body.model,
        api_key_record=api_key_record,
    )
