# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
OpenAI-compatible API endpoints (#4447).

Exposes:
  POST /v1/chat/completions  — accepts OpenAI-format requests, delegates to
                               ProviderRegistry, returns OpenAI-format responses
  GET  /v1/models            — lists available models from ProviderRegistry

Auth: Bearer token in Authorization header, validated via AutoBot's own JWT
middleware.  Unknown model values fall back to the first available provider's
default.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from typing import Any, AsyncIterator, Dict, List, Tuple
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from api.compat_stream import (
    OPENAI_ERROR_LINE,
    delta_chunk_sse,
    failed_usage_fields,
    openai_finish_reason,
    record_quietly,
    streamed_finish_reason,
    text_until_failure,
)
from api.schemas_code import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    OAIChoice,
    OAIChoiceMessage,
    OAIDeltaMessage,
    OAIModelCard,
    OAIModelListResponse,
    OAIUsage,
)
from auth_middleware import get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.token_count import estimate_nonzero
from chat_command_gate import guard_client_turns
from llm_shared import get_provider_registry
from llm_shared.model_fallback_coordinator import get_fallback_coordinator
from llm_shared.models import LLMRequest
from llm_shared.provider_degradation import AllCredentialsNeedReauthError
from llm_shared.provider_egress import switch_refusal
from llm_shared.run_credentials import get_llm_principal, llm_principal_scope_for, stream_with_llm_principal
from llm_shared.tiered_routing.registry import get_active_router
from llm_shared.tiered_routing.tier_router import get_tiered_router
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

router = APIRouter(tags=["openai-compat"])

# ---------------------------------------------------------------------------
# Reserved model names for server-side tiered routing (#6592)
# ---------------------------------------------------------------------------
# Callers may pass these instead of a concrete model name to opt into
# AutoBot's tiered routing. "auto" uses the configured strategy; "auto-fast"
# forces the simple tier; "auto-quality" forces the complex tier.
_AUTO_MODEL_NAMES = frozenset({"auto", "auto-fast", "auto-quality"})

# ---------------------------------------------------------------------------
# Rate limiting — per-IP sliding window via the canonical RateLimiter (#7271)
# ---------------------------------------------------------------------------
#
# #6588 hand-rolled the Redis sorted-set + in-process fallback here; #7271 and
# #18087 folded it into autobot_shared.rate_limiter. LOCAL keeps enforcing per
# worker while Redis is down (this endpoint is public; fail-open would switch
# the control off), which is what the per-IP limiter did before.

from autobot_shared.proxy_utils import get_client_ip
from autobot_shared.rate_limiter_window import WindowFailurePolicy, WindowQuota

_oai_limiter = WindowQuota.for_scope(
    "oai",
    policy=WindowFailurePolicy.LOCAL,
    max_requests=60,
    window_seconds=60,
    limit_env="AUTOBOT_OAI_RATE_LIMIT",
)


def _remote_addr(request: Request) -> str:
    """The client address for rate limiting, through the shared trusted-proxy rule.

    #17848: this read the leftmost X-Forwarded-For with no trusted-proxy check,
    so any caller chose its own rate-limit key. ``get_client_ip`` honours the
    header only from a trusted proxy and reads the appended chain from the right.
    """
    return get_client_ip(request) or "unknown"


# ---------------------------------------------------------------------------
# Auth helper — re-uses AutoBot JWT middleware
# ---------------------------------------------------------------------------


async def _get_user(request: Request) -> Dict[str, Any]:
    """Validate Bearer token and return AutoBot user dict.

    Raises HTTPException 401 if auth fails.
    """
    try:
        return await get_current_user(request)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("OpenAI compat auth error: %s", describe_failure(exc))
        raise HTTPException(status_code=401, detail="Unauthorized")


def _extract_bearer(request: Request) -> str | None:
    """Return the raw Bearer token string, or None if absent/malformed."""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return None


async def _resolve_auth(request: Request) -> Tuple[Dict[str, Any] | None, LLMApiKeyRecord | None]:
    """Dual-auth: accept either a platform JWT or a virtual sk-... API key.

    Returns (user_dict, api_key_record). Exactly one of them will be non-None.
    Raises HTTPException 401 if neither form of auth succeeds.
    """
    bearer = _extract_bearer(request)
    if bearer and bearer.startswith("sk-"):
        svc = get_llm_api_key_service()
        record = await svc.authenticate_key(bearer)
        if record is None:
            raise HTTPException(status_code=401, detail="Invalid or revoked API key")
        return None, record
    # Fall back to platform JWT
    user = await _get_user(request)
    return user, None


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


async def _enforce_virtual_key(api_key_record, model: str) -> None:
    """Virtual-key enforcement shared by the OpenAI and Anthropic routes (#6590): model whitelist + budget."""
    if api_key_record is None:
        return
    from services.llm_api_key_service import LLMApiKeyService

    if model not in _AUTO_MODEL_NAMES and model != "autobot-default":
        if not LLMApiKeyService.model_allowed(api_key_record, model):
            raise HTTPException(
                status_code=403,
                detail="Model not permitted for this API key",
                headers={"x-llm-key-allowed-models": ",".join(api_key_record.allowed_models)},
            )
    allowed, _remaining = await get_llm_api_key_service().check_budget(api_key_record)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Monthly budget exhausted",
            headers={"x-llm-budget-remaining": "0"},
        )


async def _select_provider_or_503(registry, llm_request: LLMRequest):
    """Resolve the serving provider, or raise 503 -- with a distinct reason when every credential is dead.

    "All credentials need re-auth" (#15022) is an operator action, not a capacity problem, so it
    carries its own detail instead of "No LLM providers available".
    """
    try:
        provider = await registry.get_provider_for_request(request=llm_request)
    except AllCredentialsNeedReauthError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if provider is None:
        # the switch is the operator's choice, not a capacity problem
        reason = await switch_refusal(registry, model_name=llm_request.model_name)
        raise HTTPException(status_code=503, detail=reason or "No LLM providers available")
    return provider


async def _resolve_auto_model(model: str, messages: list) -> str:
    """Resolve an auto-* alias using the configured strategy or forced tier."""
    if model == "auto-fast":
        return get_tiered_router().get_model_for_tier("simple")
    if model == "auto-quality":
        return get_tiered_router().get_model_for_tier("complex")
    # "auto" — the strategy selected by backend.llm.routing_strategy (#18297).
    selected, _ = get_active_router().route(messages, requested_model=model)
    return selected


async def _resolve_requested_model(body: ChatCompletionRequest) -> str | None:
    """Map the requested model to a concrete name; None means provider default."""
    if body.model in _AUTO_MODEL_NAMES:
        messages_raw = [{"role": m.role, "content": m.content} for m in body.messages]
        return await _resolve_auto_model(body.model, messages_raw)
    if body.model == "autobot-default":
        return None  # set from the provider name once one is selected
    return body.model


def _response_model_or_502(resolved_model: str | None, provider) -> str:
    """Echo the concrete model name, falling back to the provider name.

    A routed response with no model identity is malformed and cannot be
    priced or represented accurately in the OpenAI response.
    """
    if resolved_model is not None:
        return resolved_model
    provider_name = getattr(provider, "provider_name", None)
    if not provider_name:
        raise HTTPException(status_code=502, detail="Unable to resolve response model")
    return provider_name


def _build_llm_request(body: ChatCompletionRequest, resolved_model: str | None = None) -> LLMRequest:
    """Convert OpenAI-format request to AutoBot LLMRequest."""
    messages = [{"role": m.role, "content": m.content} for m in body.messages]
    effective_model = resolved_model or (body.model if body.model != "autobot-default" else None)
    return LLMRequest(
        messages=messages,
        model_name=effective_model,
        temperature=body.temperature,
        max_tokens=body.max_tokens,
        max_tokens_explicit=body.max_tokens is not None,  # the client's cap reaches Ollama as num_predict (#23416)
        top_p=body.top_p if "top_p" in body.model_fields_set else None,  # unset: the provider default (#23428)
        frequency_penalty=body.frequency_penalty,
        presence_penalty=body.presence_penalty,
        stop=body.stop,
        stream=body.stream,
        usage_sink={},  # a streamed answer's finish reason comes back here (#24603)
    )


def _make_completion_id() -> str:
    return f"chatcmpl-{uuid4().hex[:24]}"


def _estimate_tokens(text: str) -> int:
    """Character-based token estimate (chars/4, rounded down, at least 1; empty text is 0).

    Used for streaming usage when the provider does not return native token
    counts per chunk.
    """
    return estimate_nonzero(text)


def _usage_chunk_sse(
    completion_id: str,
    created: int,
    model_name: str,
    include_usage: bool,
    prompt_tokens: int,
    completion_tokens: int,
    cost_usd: float,
) -> str | None:
    """Render the usage or standalone cost chunk, or None (helper for _stream_generator).

    Usage (OpenAI spec: emit only when stream_options.include_usage=true) embeds cost
    when available; a standalone cost chunk is emitted when include_usage is false so
    clients get cost info in a valid chunk (#7610).
    """
    if include_usage:
        usage = OAIUsage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            cost_usd=cost_usd if cost_usd > 0 else None,
        )
    elif cost_usd > 0:
        usage = OAIUsage(cost_usd=cost_usd)
    else:
        return None
    chunk = ChatCompletionChunk(id=completion_id, created=created, model=model_name, choices=[], usage=usage)
    return f"data: {chunk.model_dump_json(exclude_none=True)}\n\n"


async def _record_key_spend(
    api_key_record: LLMApiKeyRecord | None,
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    cost_usd: float,
) -> None:
    """Record per-key spend and publish usage event after stream completes (#6590)."""
    if api_key_record is not None:
        svc = get_llm_api_key_service()
        await svc.record_spend(api_key_record, cost_usd)
        await svc.publish_usage_event(api_key_record, model_name, prompt_tokens, completion_tokens, cost_usd)


async def _stream_generator(
    provider,
    llm_request: LLMRequest,
    completion_id: str,
    model_name: str,
    *,
    include_usage: bool = False,
    prompt_text: str = "",
    api_key_record: LLMApiKeyRecord | None = None,
) -> AsyncIterator[str]:
    """Yield SSE lines for a streaming completion."""
    created = int(time.time())
    completion_text_parts: List[str] = []

    def _sse(delta: OAIDeltaMessage, finish_reason: str | None = None) -> str:
        return delta_chunk_sse(completion_id, created, model_name, delta, finish_reason)

    # Opening chunk — role delta
    yield _sse(OAIDeltaMessage(role="assistant"))

    failures: List[Exception] = []
    async for text_chunk in text_until_failure(provider.stream_completion(llm_request), failures):
        completion_text_parts.append(text_chunk)
        yield _sse(OAIDeltaMessage(content=text_chunk))

    prompt_tokens = _estimate_tokens(prompt_text)
    completion_tokens = _estimate_tokens("".join(completion_text_parts))
    tracker = get_cost_tracker()
    cost_usd = tracker.calculate_cost(model_name, prompt_tokens, completion_tokens)

    async def record() -> None:
        await _record_key_spend(api_key_record, model_name, prompt_tokens, completion_tokens, cost_usd)
        # #16845: the per-key stream above is telemetry keyed by API key; budget policy reads LLMUsageRecords,
        # so this is written unconditionally -- gateway traffic without an API key record still spends.
        await record_token_usage(
            provider=getattr(provider, "provider_name", "") or "",
            model=model_name,
            input_tokens=prompt_tokens,
            output_tokens=completion_tokens,
            endpoint="/v1/chat/completions",
            metadata=dict(ESTIMATED_TOKENS),
            **failed_usage_fields(failures),
        )

    if failures and completion_text_parts:  # before the error, on which clients hang up; no text is no spend
        await record_quietly(record())
    # Terminal chunk
    finish_reason = openai_finish_reason(streamed_finish_reason(llm_request))
    yield OPENAI_ERROR_LINE if failures else _sse(OAIDeltaMessage(), finish_reason)

    usage_line = _usage_chunk_sse(
        completion_id, created, model_name, include_usage, prompt_tokens, completion_tokens, cost_usd
    )
    if usage_line is not None and not failures:
        yield usage_line

    yield "data: [DONE]\n\n"
    if not failures:
        await record()


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


async def _completion_json_response(
    llm_response, *, completion_id: str, resolved_model: str, requested_model: str, api_key_record
) -> JSONResponse:
    """Build the non-streaming chat.completion reply: usage, cost header, per-key spend (#6590, #16845)."""
    tokens = llm_response.usage or {}
    usage = OAIUsage(
        prompt_tokens=tokens.get("prompt_tokens", 0),
        completion_tokens=tokens.get("completion_tokens", 0),
        total_tokens=tokens.get("total_tokens", llm_response.tokens_used or 0),
    )

    # Calculate cost and store in response hidden params
    tracker = get_cost_tracker()
    cost_usd = tracker.calculate_cost(
        resolved_model,
        usage.prompt_tokens,
        usage.completion_tokens,
    )
    llm_response.hidden_params["response_cost"] = cost_usd

    # #16845: priced under resolved_model, so the record must name it too.
    await record_response_usage(
        llm_response,
        endpoint="/v1/chat/completions",
        model=resolved_model,
        metadata=dict(MEASURED_TOKENS),
    )

    response = ChatCompletionResponse(
        id=completion_id,
        created=int(time.time()),
        model=resolved_model,
        choices=[
            OAIChoice(
                index=0,
                message=OAIChoiceMessage(
                    role="assistant",
                    content=llm_response.content,
                ),
                finish_reason=openai_finish_reason(llm_response.finish_reason),
            )
        ],
        usage=usage,
    )

    # Extract cost from hidden params and add as header
    response_cost = llm_response.hidden_params.get("response_cost", 0)
    headers: Dict[str, str] = {}
    if response_cost > 0:
        headers["x-llm-cost"] = str(response_cost)
    if requested_model in _AUTO_MODEL_NAMES:
        headers["x-llm-routed-from"] = requested_model

    # Record per-key spend and publish usage event (#6590)
    if api_key_record is not None:
        svc = get_llm_api_key_service()
        await svc.record_spend(api_key_record, cost_usd)
        await svc.publish_usage_event(
            api_key_record,
            resolved_model,
            usage.prompt_tokens,
            usage.completion_tokens,
            cost_usd,
        )

    return JSONResponse(
        content=response.model_dump(exclude_none=True),
        headers=headers,
    )


def _streaming_response(
    body: ChatCompletionRequest,
    provider,
    llm_request: LLMRequest,
    completion_id: str,
    resolved_model: str,
    api_key_record: LLMApiKeyRecord | None,
) -> StreamingResponse:
    """Build the SSE response for a streaming chat completion."""
    include_usage = bool(body.stream_options and body.stream_options.include_usage)
    prompt_text = "\n".join(m.content for m in body.messages)
    # For streaming, cost cannot be determined accurately until stream completes
    # (token counts are not known upfront). Per acceptance criteria, header is
    # absent when cost cannot be determined. Non-streaming path includes the header.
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
            _stream_generator(
                provider,
                llm_request,
                completion_id,
                resolved_model,
                include_usage=include_usage,
                prompt_text=prompt_text,
                api_key_record=api_key_record,
            ),
        ),
        media_type="text/event-stream",
        headers=stream_headers,
    )


@router.post("/chat/completions", response_model=None)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="chat_completions",
    error_code_prefix="OPENAI_COMPAT",
)
async def chat_completions(
    body: ChatCompletionRequest,
    request: Request,
) -> Any:
    """OpenAI-compatible chat completions endpoint (#4447).

    Accepts Bearer token auth (platform JWT or virtual sk-... key), delegates
    to ProviderRegistry, returns OpenAI-format response (streaming or non-streaming).
    Virtual keys enforce per-key monthly budget and model whitelist (#6590).
    """
    _user, api_key_record = await _resolve_auth(request)
    await _oai_limiter.check_or_429(_remote_addr(request))
    await _enforce_virtual_key(api_key_record, body.model)  # model whitelist + budget (#6590)
    # #19241: a JWT user's own signed-in provider token first; a team sk- key names no user (system, then API key).
    with llm_principal_scope_for(_user):
        return await _complete_chat(body, api_key_record)


async def _complete_chat(body: ChatCompletionRequest, api_key_record: LLMApiKeyRecord | None) -> Any:
    """Route, call and format one chat completion, under the caller's LLM principal (#19241)."""
    guard_client_turns(body.messages)  # #24482
    await enforce_chat_budget()  # 402 when the user's or tenant's budget is exhausted (#16845)
    # Resolve auto-* model aliases to concrete model names via tiered routing (#6592)
    resolved_model = await _resolve_requested_model(body)

    llm_request = _build_llm_request(body, resolved_model=resolved_model)
    named = None if body.model == "autobot-default" or body.model in _AUTO_MODEL_NAMES else body.model
    registry, failure = await route_request(get_provider_registry(), llm_request, named_model=named)  # #23730
    if failure:
        raise HTTPException(status_code=503, detail=failure)

    provider = await _select_provider_or_503(registry, llm_request)
    if not inspect.isasyncgenfunction(provider.stream_completion):
        raise ValueError(f"Provider {provider.provider_name!r} stream_completion must be an async generator function")

    completion_id = _make_completion_id()
    resolved_model = _response_model_or_502(llm_request.model_name, provider)

    if body.stream:
        return _streaming_response(body, provider, llm_request, completion_id, resolved_model, api_key_record)

    # Non-streaming path — use fallback coordinator for quota-triggered model switch
    llm_response = await get_fallback_coordinator().execute_with_fallback(llm_request, registry)
    if llm_response.error:
        raise HTTPException(status_code=502, detail=llm_response.error)

    return await _completion_json_response(
        llm_response,
        completion_id=completion_id,
        resolved_model=resolved_model,
        requested_model=body.model,
        api_key_record=api_key_record,
    )


@router.get("/models", response_model=OAIModelListResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="list_models",
    error_code_prefix="OPENAI_COMPAT",
)
async def list_models(request: Request) -> OAIModelListResponse:
    """OpenAI-compatible models list endpoint (#4447).

    Returns all models available across registered providers.
    """
    await _resolve_auth(request)

    registry = get_provider_registry()
    created = int(time.time())
    model_cards: List[OAIModelCard] = []
    seen: set = set()

    for provider_info in registry.list_providers():
        provider_name = provider_info["name"]
        provider = registry.get_provider_by_name(str(provider_name))
        if provider is None:
            continue
        try:
            models = await asyncio.wait_for(provider.list_models(), timeout=5.0)
            for m in models:
                if m not in seen:
                    seen.add(m)
                    model_cards.append(OAIModelCard(id=m, created=created, owned_by=str(provider_name)))
        except Exception as exc:
            logger.debug("list_models failed for %s: %s", provider_name, exc)

    # Always include a sentinel entry so the list is non-empty
    if not model_cards:
        model_cards.append(OAIModelCard(id="autobot-default", created=created))

    # Prepend reserved auto-routing aliases (#6592)
    auto_cards = [
        OAIModelCard(id="auto", created=created, owned_by="autobot"),
        OAIModelCard(id="auto-fast", created=created, owned_by="autobot"),
        OAIModelCard(id="auto-quality", created=created, owned_by="autobot"),
    ]
    model_cards = auto_cards + [c for c in model_cards if c.id not in _AUTO_MODEL_NAMES]

    return OAIModelListResponse(data=model_cards)
