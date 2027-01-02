# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Embed widget chat endpoint (GH#9047).

Provides an unauthenticated POST endpoint consumed by the AutobotWidget
custom element.  The embed widget runs on third-party pages and cannot
hold session cookies or Bearer tokens, so this endpoint accepts an
optional X-Org-Id header for future multi-tenant scoping but requires
no auth.

Endpoints:
    POST /api/chats/embed/message  — send a message, receive JSON reply

Config:
    AUTOBOT_EMBED_ALLOWED_ORIGINS — comma-separated list of allowed request
        origins, e.g. "https://example.com,https://app.acme.io".
        When set to "*" (the default) all origins are permitted (backward
        compatible open mode).  When any specific origins are listed only
        those origins may call the embed endpoint; requests from other
        origins receive 403 (GH#9117).

Rate Limiting (GH#9117):
    Per-IP rate limiting using the shared RateLimiter with "anonymous" tier
    defaults (20 req/min, 500 req/hour). Requests exceeding the limit receive
    429 with Retry-After header.
"""

import json
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from autobot_shared.logging_manager import get_logger
from autobot_shared.proxy_utils import get_client_ip
from autobot_shared.rate_limiter import RateLimiter
from autobot_shared.ssot_constants import CategoryDefaults
from chat_command_gate import commands_refused
from security.chat_message_safety import scan_chat_message

logger = get_logger(__name__)

router = APIRouter(tags=["chat", "embed"])

# ---------------------------------------------------------------------------
# Rate limiter (GH#9117)
# ---------------------------------------------------------------------------
_embed_rate_limiter = RateLimiter(
    scope_prefix="embed",
    default_tier="anonymous",  # 20 req/min, 500 req/hour
)

# Trusted proxy IPs for X-Forwarded-For header validation (GH#9117)
# Only honor X-Forwarded-For when the immediate peer is in this allowlist
# to prevent rate-limit bypass via header spoofing.
_TRUSTED_PROXIES_ENV = "AUTOBOT_EMBED_TRUSTED_PROXIES"
_TRUSTED_PROXIES_RAW = os.environ.get(_TRUSTED_PROXIES_ENV, "").strip()
_TRUSTED_PROXIES: frozenset[str] = (
    frozenset(ip.strip() for ip in _TRUSTED_PROXIES_RAW.split(",") if ip.strip())
    if _TRUSTED_PROXIES_RAW
    else frozenset()
)

if _TRUSTED_PROXIES:
    logger.info(
        "Embed trusted proxies: %d configured — X-Forwarded-For honored only from: %s",
        len(_TRUSTED_PROXIES),
        ", ".join(sorted(_TRUSTED_PROXIES)),
    )
else:
    logger.info(
        "Embed trusted proxies: none — rate limiting by direct connection IP only " "(set %s if behind reverse proxy)",
        _TRUSTED_PROXIES_ENV,
    )


def _get_client_ip(request: Request) -> str:
    """Extract client IP for rate limiting, validating X-Forwarded-For against trusted proxies.

    Only trusts X-Forwarded-For when the immediate peer is in AUTOBOT_EMBED_TRUSTED_PROXIES
    to prevent rate-limit bypass via header spoofing (GH#9117).
    """
    # #17848: the shared rule, with this router's own trusted set. The copy here
    # took the LEFTMOST X-Forwarded-For element, which a client behind the
    # trusted proxy writes itself; the shared helper reads the chain from the right.
    return get_client_ip(request, trusted_proxies=_TRUSTED_PROXIES) or "unknown"


# ---------------------------------------------------------------------------
# Origin allowlist (GH#9117)
# ---------------------------------------------------------------------------
_EMBED_ALLOWED_ORIGINS_ENV = "AUTOBOT_EMBED_ALLOWED_ORIGINS"
_EMBED_ALLOWED_ORIGINS_RAW: str = os.environ.get(_EMBED_ALLOWED_ORIGINS_ENV, "*").strip()

# When the env var is "*" (default) enforcement is disabled for backward compat.
_EMBED_ORIGIN_ENFORCEMENT_ENABLED: bool = _EMBED_ALLOWED_ORIGINS_RAW != "*"
_EMBED_ALLOWED_ORIGINS: frozenset[str] = (
    frozenset(o.strip() for o in _EMBED_ALLOWED_ORIGINS_RAW.split(",") if o.strip())
    if _EMBED_ORIGIN_ENFORCEMENT_ENABLED
    else frozenset()
)

if _EMBED_ORIGIN_ENFORCEMENT_ENABLED:
    logger.info(
        "Embed origin allowlist active (%d entries): %s",
        len(_EMBED_ALLOWED_ORIGINS),
        ", ".join(sorted(_EMBED_ALLOWED_ORIGINS)),
    )
else:
    logger.info("Embed origin allowlist: open (*) — set %s to restrict", _EMBED_ALLOWED_ORIGINS_ENV)


def _check_embed_origin(request: Request) -> str | None:
    """Return the validated origin string, or None when enforcement is off.

    Raises JSONResponse (403) when enforcement is active and the request
    origin is not in the allowlist.
    """
    if not _EMBED_ORIGIN_ENFORCEMENT_ENABLED:
        return None
    origin = request.headers.get("origin", "")
    if not origin or origin not in _EMBED_ALLOWED_ORIGINS:
        logger.warning("embed: blocked request from disallowed origin %r", origin or "(none)")
        raise HTTPException(status_code=403, detail="Origin not allowed")
    return origin


def _origin_forbidden() -> JSONResponse:
    return JSONResponse({"detail": "Origin not allowed"}, status_code=403)


def _acao_header(origin: str | None) -> str:
    """Return the Access-Control-Allow-Origin header value for a response."""
    return origin if origin else "*"


class EmbedMessageRequest(BaseModel):
    message: str


async def _get_llm_service(request: Request) -> Any:
    from services.llm_service import get_llm_service
    from utils.lazy_singleton import lazy_init_singleton

    llm_service = lazy_init_singleton(request.app.state, "llm_service", get_llm_service)
    if llm_service is None:
        logger.error("LLMService initialization failed for embed endpoint")
        raise HTTPException(status_code=503, detail="LLM service unavailable")
    return llm_service


async def _stream_embed(llm_service: Any, message: str):
    """Yield SSE chunks compatible with the AutobotWidget SSE reader."""
    try:
        if hasattr(llm_service, "stream_response"):
            async for chunk in llm_service.stream_response(message, session_id=None):
                data = json.dumps({"content": chunk.get("content", "")})
                yield f"data: {data}\n\n"
        else:
            response = await llm_service.chat(messages=[{"role": CategoryDefaults.ROLE_USER, "content": message}])
            content = response.content if not response.error else "Sorry, something went wrong."
            data = json.dumps({"content": content})
            yield f"data: {data}\n\n"
        yield "data: [DONE]\n\n"
    except Exception as exc:
        logger.error("embed stream error: %s", exc)
        yield f"data: {json.dumps({'content': 'Sorry, something went wrong.'})}\n\n"
        yield "data: [DONE]\n\n"


@router.post("/chats/embed/message")
async def embed_message(
    body: EmbedMessageRequest,
    request: Request,
) -> JSONResponse:
    """Accept a chat message from the embed widget and return an AI reply.

    Supports both plain JSON and SSE streaming.  The response format is
    selected by the ``Accept`` header:
    - ``text/event-stream`` → SSE stream
    - anything else (default) → JSON ``{"content": "..."}``

    No authentication required — the endpoint is designed for unauthenticated
    embed contexts.  Origin enforcement via AUTOBOT_EMBED_ALLOWED_ORIGINS
    and per-IP rate limiting (GH#9117).
    """
    origin = _check_embed_origin(request)
    acao = _acao_header(origin)

    # Rate limit check (GH#9117)
    client_ip = _get_client_ip(request)
    allowed = await _embed_rate_limiter.acquire(client_ip)
    if not allowed:
        retry_after = await _embed_rate_limiter.get_retry_after_seconds(client_ip)
        logger.warning("embed: rate limit exceeded for IP %s (retry after %ds)", client_ip, retry_after)
        return JSONResponse(
            {"detail": "Rate limit exceeded. Please try again later."},
            status_code=429,
            headers={
                "Retry-After": str(retry_after),
                "Access-Control-Allow-Origin": acao,
            },
        )

    accept = request.headers.get("accept", "")
    message = body.message.strip()
    if not message:
        return JSONResponse({"content": ""}, status_code=200)

    if refused := commands_refused(message):  # #24482: the widget's sender is not signed in
        if "text/event-stream" in accept:
            events = [f"data: {json.dumps({'content': refused})}\n\n", "data: [DONE]\n\n"]
            headers = {"Access-Control-Allow-Origin": acao}
            return StreamingResponse(iter(events), media_type="text/event-stream", headers=headers)
        return JSONResponse({"content": refused}, headers={"Access-Control-Allow-Origin": acao})

    # #19786: this unauthenticated route is a chat entry point like the ones in api/chat.py. The scan
    # sits before the branch, so no path reaches the model with the raw message.
    try:
        message = scan_chat_message(message)
    except HTTPException as exc:
        return JSONResponse(
            {"detail": exc.detail}, status_code=exc.status_code, headers={"Access-Control-Allow-Origin": acao}
        )

    llm_service = await _get_llm_service(request)

    if "text/event-stream" in accept:
        return StreamingResponse(
            _stream_embed(llm_service, message),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "Access-Control-Allow-Origin": acao,
                "Access-Control-Allow-Headers": "Content-Type, X-Org-Id",
            },
        )

    try:
        response = await llm_service.chat(messages=[{"role": CategoryDefaults.ROLE_USER, "content": message}])
        content = response.content if not response.error else "Sorry, something went wrong. Please try again."
    except Exception as exc:
        logger.error("embed message error: %s", exc)
        content = "Sorry, something went wrong. Please try again."

    return JSONResponse(
        {"content": content},
        headers={"Access-Control-Allow-Origin": acao},
    )


@router.options("/chats/embed/message")
async def embed_message_preflight(request: Request) -> JSONResponse:
    """CORS preflight for embed widget cross-origin requests (GH#9117)."""
    # Rate limit preflight requests to prevent abuse (GH#9117)
    client_ip = _get_client_ip(request)
    allowed = await _embed_rate_limiter.acquire(client_ip)
    if not allowed:
        retry_after = await _embed_rate_limiter.get_retry_after_seconds(client_ip)
        logger.warning("embed preflight: rate limit exceeded for IP %s", client_ip)
        return JSONResponse(
            {},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )

    if _EMBED_ORIGIN_ENFORCEMENT_ENABLED:
        origin = request.headers.get("origin", "")
        if not origin or origin not in _EMBED_ALLOWED_ORIGINS:
            return _origin_forbidden()
        acao = origin
    else:
        acao = "*"

    return JSONResponse(
        {},
        headers={
            "Access-Control-Allow-Origin": acao,
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, X-Org-Id",
        },
    )
