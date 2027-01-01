# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Backend SDP proxy for realtime voice (GH#7342, multi-provider via #9025).
Cost + duration telemetry wired in (GH#7421).

Accepts a WebRTC SDP offer (or websocket handshake blob) from the browser and
dispatches it to the *selected* realtime voice provider via the provider
registry (#9025). There is no default provider: AUTOBOT_VOICE_REALTIME_PROVIDER
or an administrator's saved switch has to choose one (#17736), and the client
has to name the same one it showed the user (#23708). Upstream credentials never
reach the browser.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import asdict
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field, ValidationError, model_validator

from api.schemas_realtime_session import RealtimeSessionSummary, SessionEndReasonResponse
from api.user_management.dependencies import get_current_user
from api.voice_bundle_helpers import voice_bundle_user_id
from auth_middleware import check_admin_permission
from autobot_shared.auth.permissions import Role, is_admin_role
from autobot_shared.error_boundaries import PassThroughError
from autobot_shared.logging_manager import get_logger
from autobot_shared.realtime_headers import (
    REALTIME_PROVIDER_HEADER,
    REALTIME_SESSION_ID_HEADER,
    REALTIME_TOOLS_HEADER,
)
from autobot_shared.ssot_config import get_config
from autobot_shared.ssot_value import declared_default
from services.voice_realtime_access import may_write_session
from services.voice_realtime_calls import CallNotRecorded, get_voice_realtime_calls
from services.voice_realtime_cost import PriceListUnavailable, complete_price
from services.voice_realtime_usage import UsageNotSaved
from voice_processing.realtime.base import RealtimeProviderError
from voice_processing.realtime.registry import (
    get_active_provider_id,
    get_active_realtime_provider,
    list_realtime_providers,
    set_active_provider,
)

logger = get_logger(__name__)

# #16375: every route here spends something on the caller's behalf — an upstream
# realtime negotiation, a billed token budget, or an MCP tool invocation — so the
# router authenticates. The browser sends credentials (useRealtimeVoice.ts, ApiClient).
router = APIRouter(dependencies=[Depends(get_current_user)])

#: Largest page ``GET /sessions`` serves.
_MAX_SESSION_LIST_LIMIT = 100

#: A reply that ended one of these ways never ends the call: usage that cannot be priced leaves it not measured.
_UNFINISHED_REPLIES = frozenset({"cancelled", "failed", "incomplete"})

#: What the client is told when a negotiation fails, by status; the provider's own words are only logged.
_NEGOTIATION_FAILURES = {503: "Voice service is not available"}
_NEGOTIATION_FAILED = "Could not reach the voice service"
_PROVIDER_CHANGED = "The voice provider changed; reload and try again"
_PRICE_UNKNOWN = "The price of the realtime voice model is not known"
_PRICE_LIST_UNAVAILABLE = "The price list is not available right now; try again shortly"

#: What the client is told when a usage cap ends a session, by reason; the exact limit is only logged.
_CAP_BREACH_ANSWERS = {
    "duration_cap": {"status": "cap_breach", "reason": "duration_cap", "message": "session ended: time limit reached"},
    "cost_cap": {"status": "cap_breach", "reason": "cost_cap", "message": "session ended: cost limit reached"},
    "cost_unknown": {
        "status": "cap_breach",
        "reason": "cost_unknown",
        "message": "session ended: cost cannot be calculated",
    },
}


# ── Telemetry endpoint models (Issue #7421) ───────────────────────────────────


class SessionEndRequest(BaseModel):
    reason: str = "normal"


class ResponseDoneRequest(BaseModel):
    input_tokens: int = Field(0, ge=0)
    output_tokens: int = Field(0, ge=0)
    cached_input_tokens: int = Field(0, ge=0)
    # The provider's split of the counts above (#16326); None: not sent, so the usage cannot be priced
    audio_input_tokens: int | None = Field(None, ge=0)
    audio_output_tokens: int | None = Field(None, ge=0)
    cached_audio_tokens: int | None = Field(None, ge=0)
    audio_in_s: float = Field(0.0, ge=0)
    audio_out_s: float = Field(0.0, ge=0)
    status: str | None = None  # how the reply ended; None or an unrecognised one is read as completed

    @model_validator(mode="wrap")
    @classmethod
    def _unreadable_usage_is_no_usage(cls, data: Any, handler: Any) -> Any:
        """A report with a count that cannot be read (null, negative, not a number) is taken as one that states
        no usage, so it is still recorded. A body that is not an object is refused.
        """
        try:
            return handler(data)
        except ValidationError:
            if not isinstance(data, dict):
                raise
            logger.warning("voice_realtime: a usage report could not be read; taken as one without usage")
            status = data.get("status")
            return handler({"status": status if isinstance(status, str) else None})


class ToolCallRequest(BaseModel):
    call_id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    session_id: str | None = None


# ── Provider selection models (Issue #9025) ───────────────────────────────────


class RealtimeProviderInfo(BaseModel):
    id: str
    name: str
    configured: bool
    transport: str
    supports_tools: bool
    supports_audio_output: bool
    supports_cost_tracking: bool


class RealtimeProvidersResponse(BaseModel):
    selected: str
    providers: list[RealtimeProviderInfo]


class SetRealtimeProviderRequest(BaseModel):
    provider: Optional[str] = None


def _get_model() -> str:
    cfg = get_config()
    return cfg.misc.voice_realtime_model or declared_default("misc.voice_realtime_model")


async def _start_telemetry(session_id: str, user_id: str | None, model: str, price: Any) -> None:
    """Record the session and its owner (#7421, #23695); a telemetry failure never breaks the session."""
    try:
        from services.voice_realtime_telemetry import get_voice_realtime_telemetry

        await get_voice_realtime_telemetry().session_start(
            session_id=session_id, user_id=user_id, model=model, price=price.to_dict() if price else None
        )
    except Exception as exc:
        logger.warning("voice_realtime telemetry start failed: %s", exc)


async def _select_provider() -> Any:
    """The chosen provider; without a usable one, 503 before any audio or SDP leaves (#17736)."""
    try:
        return await asyncio.to_thread(get_active_realtime_provider)  # #23409: is_configured reads the vault
    except RealtimeProviderError as exc:
        logger.warning("Realtime voice refused: %s", exc)
        raise HTTPException(status_code=503, detail={"success": False, "message": _NEGOTIATION_FAILURES[503]})


def _require_shown_provider(provider: Any, shown: str) -> None:
    """409 unless the chosen provider is the one the interface named to this user (#23708)."""
    if provider.provider_id != shown:
        logger.warning("Realtime voice refused: the chosen provider is not the one the client showed")
        raise HTTPException(status_code=409, detail={"success": False, "message": _PROVIDER_CHANGED})


async def _require_known_price(model: str) -> Any:
    """The price the session is admitted at.

    Refused before anything is sent: 503 ``price_list_unavailable``, 424 ``price_unknown`` (#16326).
    """
    try:
        price = await complete_price(model)
    except PriceListUnavailable:
        detail = {"success": False, "code": "price_list_unavailable", "message": _PRICE_LIST_UNAVAILABLE}
        raise HTTPException(status_code=503, detail=detail)
    if price is None:
        logger.warning("Realtime voice refused: model %r has no complete price", model)
        detail = {"success": False, "code": "price_unknown", "message": _PRICE_UNKNOWN}
        raise HTTPException(status_code=424, detail=detail)
    return price


async def _allowed_tools(current_user: dict) -> tuple[Any, list]:
    """The MCP bridge and the tools this user may use: a session is opened with them and a call checked against them."""
    from services.realtime_mcp_bridge import get_realtime_bridge

    role = current_user.get("role") or Role.USER.value
    bridge = await get_realtime_bridge(is_admin=is_admin_role(role))  # #12717
    user_id = voice_bundle_user_id(current_user)  # the same key the listing endpoint resolves the bundle by
    if not user_id:  # a tool set is chosen per user: with no user to choose it for, there is none
        return bridge, []
    return bridge, await bridge.list_realtime_tools(user_id=user_id, role=role)


async def _session_tools(provider: Any, current_user: dict) -> list[dict] | None:
    """The tools to open the session with (#23707); None when they could not be listed."""
    if not provider.capabilities.supports_tools:
        return []
    try:
        _, tools = await _allowed_tools(current_user)
    except Exception as exc:  # the call opens with no tools, never with a list nobody checked
        logger.warning("Realtime voice opens without tools, they could not be listed: %s", exc)
        return None
    return [asdict(tool) for tool in tools]


async def _open_call(provider: Any, offer: str, tools: list[dict], session_id: str, model: str) -> tuple[Any, bool]:
    """The answer, and whether the tools were left out: a session refused with them is tried once without."""
    try:
        return await provider.negotiate(offer=offer, tools=tools, session_id=session_id, model=model), False
    except RealtimeProviderError as exc:
        if not (tools and exc.refused):
            raise
        logger.warning("Realtime provider %r refused the session with tools; trying without", provider.provider_id)
    return await provider.negotiate(offer=offer, tools=[], session_id=session_id, model=model), True


async def _negotiate(provider: Any, offer: str, tools: list[dict], session_id: str, model: str) -> tuple[Any, bool]:
    """The provider's answer to the offer; a provider failure becomes its HTTP error."""
    try:
        return await _open_call(provider, offer, tools, session_id, model)
    except RealtimeProviderError as exc:
        logger.warning("Realtime provider %r negotiation failed: %s", provider.provider_id, exc)
        message = _NEGOTIATION_FAILURES.get(exc.status, _NEGOTIATION_FAILED)
        raise HTTPException(status_code=exc.status, detail={"success": False, "message": message})
    except Exception as exc:
        logger.error("Unexpected error negotiating realtime session: %s", exc)
        raise HTTPException(
            status_code=500,
            detail={"success": False, "message": "Internal error in voice service"},
        )


async def _record_call(provider: Any, negotiation: Any, session_id: str, user_id: str | None) -> None:
    """Keep what the server needs to end the call; 503 for a call it could not end later."""
    if not provider.capabilities.supports_hangup:
        return
    try:
        await get_voice_realtime_calls().register(session_id, provider.provider_id, negotiation.call_id, user_id)
    except CallNotRecorded as exc:
        logger.error("Realtime voice refused session_id=%s: %s", session_id, exc)
        raise HTTPException(status_code=503, detail={"success": False, "message": _NEGOTIATION_FAILURES[503]})


@router.post("/session")
async def create_realtime_session(
    sdp: str = Form(..., media_type="text/plain"),
    provider: str = Form(...),
    current_user: dict = Depends(get_current_user),
) -> Response:
    """
    SDP offer proxy for the selected provider. The server builds the session, tools included (#23707).

    Accepts multipart form fields:
      - sdp (text/plain): WebRTC SDP offer from the browser
      - provider: the id of the provider the interface named to the user

    Returns the provider's negotiation answer. For WebRTC providers this is the
    SDP answer with Content-Type: application/sdp. Provider errors map to 503
    (not configured) or 502 (upstream failure). Refused before anything is sent:
    409 for another provider, 424 for a model with no price, 503 without a price list.
    """
    session_id = str(uuid.uuid4())
    chosen = await _select_provider()
    _require_shown_provider(chosen, provider)
    model = _get_model()  # read once: the model checked is the one opened and recorded
    price = await _require_known_price(model)
    tools = await _session_tools(chosen, current_user)
    negotiation, dropped = await _negotiate(chosen, sdp, tools or [], session_id, model)
    user_id = voice_bundle_user_id(current_user)
    await _record_call(chosen, negotiation, session_id, user_id)
    await _start_telemetry(session_id, user_id, model, price)

    headers = {REALTIME_SESSION_ID_HEADER: session_id, REALTIME_PROVIDER_HEADER: chosen.provider_id}
    if tools is None or dropped:
        headers[REALTIME_TOOLS_HEADER] = "unavailable"
    headers.update(negotiation.headers)
    return Response(content=negotiation.answer, media_type=negotiation.media_type, headers=headers)


# ── Provider selection endpoints (Issue #9025) ────────────────────────────────


@router.get("/providers", response_model=RealtimeProvidersResponse)
async def list_providers() -> dict:
    """List realtime voice providers + the active selection (never returns keys)."""
    selected = await asyncio.to_thread(get_active_provider_id)  # reads the settings file
    return {"selected": selected, "providers": await asyncio.to_thread(list_realtime_providers)}


# Admin, not just authenticated: set_active_provider changes the selection for
# every session, not the caller's own.
@router.patch(
    "/providers",
    response_model=RealtimeProvidersResponse,
    dependencies=[Depends(check_admin_permission)],
)
async def set_provider(body: SetRealtimeProviderRequest) -> dict:
    """Set the active realtime provider, saved for every worker and across restarts.

    Pass {"provider": null} to clear the switch and fall back to the
    configured choice (none when AUTOBOT_VOICE_REALTIME_PROVIDER is unset).
    """
    try:
        await asyncio.to_thread(set_active_provider, body.provider)
    except PassThroughError:
        raise  # a refused settings write is a ValueError too, and not a bad provider (#23738)
    except ValueError as exc:
        logger.warning("Realtime provider selection refused: %s", exc)
        raise HTTPException(status_code=422, detail="Unknown realtime provider") from exc
    selected = await asyncio.to_thread(get_active_provider_id)
    return {"selected": selected, "providers": await asyncio.to_thread(list_realtime_providers)}


# ── Telemetry endpoints (Issue #7421) ─────────────────────────────────────────


@router.post("/session/{session_id}/end")
async def end_realtime_session(
    session_id: str, body: SessionEndRequest, current_user: dict = Depends(get_current_user)
) -> dict:
    """Finalise telemetry for a Realtime session; a telemetry failure is logged, never a 500."""
    from services.voice_realtime_telemetry import DisconnectReason, get_voice_realtime_telemetry

    try:
        reason = DisconnectReason(body.reason)
    except ValueError:
        reason = DisconnectReason.NORMAL
    caller = voice_bundle_user_id(current_user)
    if await may_write_session(session_id, caller):
        # A page that saw the call close reports an error; where the time limit closed it, the record says so.
        if await get_voice_realtime_calls().ended_reason(session_id, caller):
            reason = DisconnectReason.DURATION_CAP
        await _telemetry_call(
            "end", session_id, get_voice_realtime_telemetry().session_end(session_id=session_id, reason=reason)
        )
        await get_voice_realtime_calls().end_for(session_id, caller)
    return {"status": "ok", "session_id": session_id}


@router.get("/session/{session_id}/end_reason", response_model=SessionEndReasonResponse)
async def realtime_session_end_reason(session_id: str, current_user: dict = Depends(get_current_user)) -> dict:
    """How the server ended the caller's own call (#24418).

    Another user's session and an unknown one get the same answer, ``{"reason": null}``.
    """
    caller = voice_bundle_user_id(current_user)
    return {"reason": await get_voice_realtime_calls().ended_reason(session_id, caller)}


async def _telemetry_call(what: str, session_id: str, call) -> None:
    """Await a telemetry write; log a failure at warning with the session id and carry on (#21678)."""
    try:
        await call
    except Exception as exc:
        logger.warning("voice_realtime telemetry %s failed session_id=%s: %s", what, session_id, exc)


def _token_kinds(body: ResponseDoneRequest) -> dict[str, int]:
    """The split of one response's tokens (#16326). A report that cannot be priced as sent, empty or partial or
    with counts that do not add up, is never free: an unfinished reply is then not measured, and any other is
    marked unsplit (at least one token), so its cost is unknown.
    """
    split = {
        "audio_input_tokens": body.audio_input_tokens,
        "audio_output_tokens": body.audio_output_tokens,
        "cached_audio_tokens": body.cached_audio_tokens,
    }
    if None not in split.values() and _adds_up(body):
        return split
    if body.status in _UNFINISHED_REPLIES:
        logger.info("voice_realtime: a %s reply stated no usage that can be priced; not measured", body.status)
        return {"unmeasured_replies": 1}
    return {"unsplit_tokens": max(body.input_tokens + body.output_tokens, 1)}


def _adds_up(body: ResponseDoneRequest) -> bool:
    """Whether one report, on its own, states both totals and parts that fit inside them: checked as it
    arrives, because a sum over several reports can hide a part that is larger than its total.
    """
    if not {"input_tokens", "output_tokens"} <= body.model_fields_set:
        return False
    if (body.audio_in_s and not body.audio_input_tokens) or (body.audio_out_s and not body.audio_output_tokens):
        return False  # audio was heard or spoken, and no tokens are stated for it
    cached_text = body.cached_input_tokens - body.cached_audio_tokens
    return (
        body.audio_output_tokens <= body.output_tokens
        and body.cached_audio_tokens <= min(body.cached_input_tokens, body.audio_input_tokens)
        and body.audio_input_tokens + cached_text <= body.input_tokens
    )


async def _record_usage(telemetry: Any, session_id: str, body: ResponseDoneRequest) -> bool:
    """Write one response.done's usage; a failed write is logged, not raised. False when the usage is lost:
    it could not be saved and there is nothing here to keep it on.
    """
    kinds = _token_kinds(body)
    counted = {}  # a reply that is not measured adds no counts: without their split they would be priced as text
    if "unmeasured_replies" not in kinds:
        names = ("input_tokens", "output_tokens", "cached_input_tokens", "audio_in_s", "audio_out_s")
        counted = {name: getattr(body, name) for name in names}
    try:
        await telemetry.record_response_done(session_id=session_id, **counted, **kinds)
    except UsageNotSaved:
        return False
    except Exception as exc:
        logger.warning("voice_realtime telemetry response_done failed session_id=%s: %s", session_id, exc)
    return True


@router.post("/session/{session_id}/response_done")
async def ingest_response_done(
    session_id: str, body: ResponseDoneRequest, current_user: dict = Depends(get_current_user)
) -> dict:
    """Ingest a response.done payload and enforce soft-caps, even when the usage write fails."""
    from services.voice_realtime_telemetry import CapBreachError, DisconnectReason, get_voice_realtime_telemetry

    caller = voice_bundle_user_id(current_user)
    if not await may_write_session(session_id, caller):
        return {"status": "ok"}  # the answer an unknown session gets, so it says nothing about this one
    telemetry = get_voice_realtime_telemetry()
    saved = await _record_usage(telemetry, session_id, body)
    try:
        if not saved:  # usage that is lost makes the cost unknown
            raise CapBreachError(DisconnectReason.COST_UNKNOWN, "session ended: usage could not be saved")
        await telemetry.check_caps(session_id)
    except CapBreachError as exc:
        await _telemetry_call(
            "cap_breach end", session_id, telemetry.session_end(session_id=session_id, reason=exc.reason)
        )
        logger.info("voice_realtime cap reached session_id=%s: %s", session_id, exc)
        await get_voice_realtime_calls().end_for(session_id, caller)
        return _CAP_BREACH_ANSWERS[exc.reason.value]
    return {"status": "ok"}


async def _own_session_id(session_id: str | None, user_id: str | None) -> str | None:
    """*session_id* when the caller may write to it, else None: the call runs, unattributed to that session."""
    if session_id and await may_write_session(session_id, user_id):
        return session_id
    return None


@router.post("/tools/call")
async def call_realtime_tool(body: ToolCallRequest, current_user: dict = Depends(get_current_user)) -> dict:
    """The one handler for ``POST /api/voice/realtime/tools/call`` (#7343, #18721).

    Only a tool in the caller's active voice bundle may run (403 otherwise), and the call carries the
    authenticated session, user and company, never the model's (#18430). The session is the body's
    ``session_id`` only: the ``X-Session-ID`` header is a login credential and is never read here.
    """
    user_id = voice_bundle_user_id(current_user)
    bridge, tools = await _allowed_tools(current_user)
    if body.name not in {t.name for t in tools}:
        raise HTTPException(status_code=403, detail="Tool not permitted in active voice bundle")
    session_id = await _own_session_id(body.session_id, user_id)
    result = await bridge.call_tool(
        name=body.name,
        arguments=body.arguments,
        session_id=session_id,
        user_id=user_id,
        company_id=current_user.get("org_id"),
    )
    return {"call_id": body.call_id, "content": result.content, "is_error": result.is_error}


@router.get("/sessions", response_model=list[RealtimeSessionSummary])
async def list_realtime_sessions(
    user_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=_MAX_SESSION_LIST_LIMIT)] = 20,
    current_user: dict = Depends(get_current_user),
) -> list[RealtimeSessionSummary]:
    """Return recent Realtime sessions for the UsageView (#7421)."""
    from services.voice_realtime_telemetry import get_voice_realtime_telemetry

    if not is_admin_role(current_user.get("role") or Role.USER.value):
        user_id = voice_bundle_user_id(current_user)  # whatever was asked for, only their own (#23695)
        if not user_id:
            return []
    records = await get_voice_realtime_telemetry().list_recent_sessions(user_id=user_id, limit=limit)
    return [RealtimeSessionSummary.model_validate(r.to_dict()) for r in records]
