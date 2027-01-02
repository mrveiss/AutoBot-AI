# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Live Events WebSocket API (#1408)

Scoped real-time event streaming with entity-level channel subscriptions.

Protocol:
  Connect:     wss://host/ws/live?token=<jwt>
  Subscribe:   {"action": "subscribe",   "channel": "task:abc123"}
               {"action": "subscribe",   "channel": "chat:c1", "last_event_id": 42}
  Unsubscribe: {"action": "unsubscribe", "channel": "task:abc123"}
  Command:     {"action": "command", "channel": "operation:x", "command": "pause",
                "payload": {...}}
  Ping:        {"action": "ping"}
  Server ack:  {"type": "subscribed",   "channel": "...", "replayed": <int>}
               {"type": "unsubscribed", "channel": "..."}
               {"type": "resync",       "channel": "...", "reason": "..."}
               {"type": "command_result","channel": "...", "command": "...", "result": {...}}
               {"type": "pong"}
               {"type": "error",        "message": "..."}
  Live event:  {"type": "live_event", "channel": "...", "event_type": "...",
                "event_id": <int>, "payload": {...}}

Reconnect with replay (#14818): a client that tracks the highest ``event_id``
it has seen per channel may pass it back as ``last_event_id`` on subscribe.
The server replays what was missed before resuming live delivery.  When it
cannot produce a *complete* history — the marker has aged out of the retention
window, or the durable stream is unavailable — it sends ``resync`` instead of a
partial replay.  A partial history delivered as if it were whole is precisely
the silent data loss this protocol addition exists to prevent.

With several backend processes (#24508) an event reaches a subscriber whichever
process published it (``events/live_relay.py``).  A process that lost Redis and
comes back sends ``resync`` (reason ``relay_interrupted``) for each channel its
clients follow.
"""

import asyncio
import json

from fastapi import APIRouter, WebSocket
from starlette.websockets import WebSocketState

from api.ws_security import enforce_ws_origin
from autobot_shared.auth.permissions import is_admin_role
from autobot_shared.client_disconnect import PEER_CLOSED_ERRORS, is_client_disconnect, log_client_disconnect
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import resolve_principal_id
from chat_history.company_scope import ActiveCompany
from events.bus import get_event_bus
from events.channel_commands import CommandRefused, dispatch_command
from events.channel_stream import get_channel_event_stream
from knowledge.change_events import KNOWLEDGE_CHANGES_CHANNEL
from security.session_company import ACTIVE_COMPANY_KEY, connection_company, session_in_company
from services.workflow_permission_service import WorkflowPermissionService

logger = get_logger(__name__)
router = APIRouter()

_PING_INTERVAL = 30  # seconds between server-side pings


def _is_admin(user_payload: dict) -> bool:
    """Whether this connection is an administrator.

    #17359: the four call sites below each read `user_payload.get("roles", [])`
    and tested for the literal string `"admin"`. Authentication does not produce
    a `roles` list -- `auth_middleware.authenticate_websocket` builds
    `{"username": ..., "role": ...}`, singular -- so the bypass was inert on
    every real connection, and the authz tests passed because they construct
    payloads carrying `roles` themselves. A green test over a branch production
    cannot reach.

    It also refused a `superadmin` even where the key existed, which is why
    `is_admin_role` exists rather than a literal comparison (#12786, #14944).

    One helper rather than a fifth spelling: four copies of one rule is how they
    drift apart. `roles` is still honoured so a caller that supplies it -- the
    tests, and any future payload shape -- keeps working.
    """
    if is_admin_role(user_payload.get("role")):
        return True
    roles = user_payload.get("roles") or []
    return any(is_admin_role(role) for role in roles)


def _auth_required() -> bool:
    """Return True when JWT auth is enabled in app config."""
    try:
        from auth_middleware import get_auth_middleware

        return get_auth_middleware().enable_auth
    except Exception:
        return True


def _principal_without_sign_in(websocket: WebSocket) -> dict | None:
    """The person the sign-in layer answers for a caller while sign-in is off; ``None`` while it is on."""
    if _auth_required():
        return None
    from auth_middleware import get_auth_middleware

    return get_auth_middleware().get_user_from_request(websocket)


def _coerce_last_event_id(raw: object) -> int:
    """Return a usable ``last_event_id``, or 0 when absent or unusable.

    #14818: an unparseable marker must mean "replay nothing and start fresh",
    never a crash and never a silently trusted partial value.
    """
    if raw is None:
        return 0
    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.debug("Ignoring non-integer last_event_id: %r", raw)
        return 0
    return value if value > 0 else 0


async def _authorize_conversation_channel(channel: str, user_payload: dict) -> bool:
    """Authorize ``session:``/``chat:`` subscriptions (#14819, #21997).

    Conversation channels carry a user's own messages, so this fails closed. The connection's active company comes
    first, for an administrator too, as on HTTP: another company's chat is refused (``refuse_other_company``). Then
    admins bypass, the owner is allowed, everyone else is denied. The store that knows a session's company and
    owner is the chat history manager.
    """
    active = ActiveCompany(user_payload.get(ACTIVE_COMPANY_KEY))
    if _is_admin(user_payload) and active.active is None:
        return True
    _prefix, _, ident = channel.partition(":")
    if not ident:
        return False
    try:
        from utils.resource_factory import ResourceFactory

        manager = ResourceFactory.get_initialized_chat_history_manager()
        if manager is None:
            # No store to check against — deny rather than assume ownership.
            logger.warning("Conversation channel authz denied: chat history manager unavailable")
            return False
        if not await session_in_company(manager, ident, active):
            return False
        return _is_admin(user_payload) or await _owned_by(manager, ident, user_payload)
    except Exception:
        logger.exception("Conversation channel authorization failed for %s", channel)
        return False


async def _owned_by(manager, session_id: str, user_payload: dict) -> bool:
    """Whether the session's recorded owner is the caller; no record denies (#14819 fails closed).

    ``get_session_owner`` returns the *username* stored in session metadata, but a JWT may identify the caller by
    either field, so both are compared.
    """
    identities = {str(value) for value in (user_payload.get("user_id"), user_payload.get("username")) if value}
    owner = await manager.get_session_owner(session_id) if identities else None
    return owner is not None and str(owner) in identities


async def _send_error(ws: WebSocket, message: str) -> None:
    """Send an error frame to the client."""
    try:
        await ws.send_json({"type": "error", "message": message})
    except Exception:
        pass


async def _authorize_llc_channel(channel: str, user_payload: dict) -> bool:
    """Authorize subscription to tenant-scoped LLC channels (``company:``/``board:``).

    These channels carry per-company data (activity audit rows, board moves), so a
    client may only subscribe to a company it belongs to. Admins bypass. Fails
    closed on any error (#11386 security review).
    """
    if _is_admin(user_payload):
        return True
    user_id = str(user_payload.get("user_id") or user_payload.get("username") or "")
    if not user_id:
        return False
    prefix, _, ident = channel.partition(":")
    if not ident:
        return False
    try:
        from llc.services.membership_service import MembershipService
        from user_management.database import get_async_session_factory

        async with get_async_session_factory()() as session:
            company_id = ident
            if prefix == "board":
                from llc.services.board import BoardService

                board = await BoardService().get_board(session, ident)
                if board is None:
                    return False
                company_id = str(board.company_id)
            return await MembershipService().is_member(session, company_id, user_id)
    except Exception:
        logger.exception("LLC channel authorization failed for %s", channel)
        return False


def _held_workflow_access(workflow_id: str, user_payload: dict) -> bool | None:
    """The automation service's answer for a workflow it holds, else ``None``; an error denies (#24500)."""
    try:
        from services.workflow_automation.routes import get_workflow_manager
        from services.workflow_automation.workflow_ownership import may_watch_workflow

        # peek: a subscription never builds the manager; before it exists, it holds no workflow.
        return may_watch_workflow(get_workflow_manager.peek(), workflow_id, user_payload)
    except Exception:
        logger.exception("Workflow channel authorization failed for %s", workflow_id)
        return False


async def _recorded_workflow_access(workflow_id: str, user_payload: dict) -> bool | None:
    """The answer for a workflow another process holds, from the owner it recorded (#24508).

    ``None`` means no owner is recorded, so this rule has nothing to say. An unreadable record denies.
    """
    try:
        from services.workflow_automation.owner_record import recorded_workflow_owner
        from services.workflow_automation.workflow_ownership import may_watch_owned

        owner = await recorded_workflow_owner(workflow_id)
        return None if owner is None else may_watch_owned(owner, user_payload)
    except Exception as exc:
        logger.warning("Reading the owner of workflow %s failed: %s", workflow_id, type(exc).__name__)
        return False


async def _authorize_resource_channel(channel: str, user_payload: dict) -> bool:
    """Authorize ``workflow:``/``heartbeat:``/``task:`` subscriptions (#11396).

    These prefixes previously had NO tenant check — any authenticated user could
    subscribe to any id (cross-tenant leak, latent today since nothing publishes
    to them yet). Per-resource owner resolution, admins bypass, fails closed:

    - ``workflow:{id}`` — for a workflow the automation service holds, in this
      process or (by its recorded owner, #24508) another, the status routes'
      rule: its owner (#24500). For any other id, ``view``
      permission (``WorkflowPermissionService.check_permission``, viewer+).
    - ``heartbeat:{id}`` — resolve ``LLCHeartbeatRun.company_id`` and require
      company membership (mirrors the ``board:`` resolver).
    - ``task:{id}`` — no ownership store exists for task ids, so non-admins are
      DENIED until one does. ``security/content_firewall.py`` publishes there.
    """
    if _is_admin(user_payload):
        return True
    prefix, _, ident = channel.partition(":")
    if prefix == "workflow" and ident:
        held = _held_workflow_access(ident, user_payload)
        if held is None:
            held = await _recorded_workflow_access(ident, user_payload)
        if held is not None:
            return held
    user_id = (
        resolve_principal_id(user_payload) or ""
    )  # the workflow ACL subject is the principal id, never a username (#22180)
    if not user_id:
        return False
    if not ident:
        return False
    if prefix == "task":
        logger.warning("task-channel subscribe denied for %s: no task ownership store (#11396)", user_id)
        return False
    try:
        from user_management.database import get_async_session_factory

        async with get_async_session_factory()() as session:
            if prefix == "workflow":
                svc = WorkflowPermissionService(session)
                return await svc.check_permission(user_id, ident, "view")
            if prefix == "heartbeat":
                from sqlalchemy import select

                from llc.models.heartbeat_run import LLCHeartbeatRun
                from llc.services.membership_service import MembershipService

                run = (
                    await session.execute(select(LLCHeartbeatRun).where(LLCHeartbeatRun.id == ident))
                ).scalar_one_or_none()
                if run is None:
                    return False
                return await MembershipService().is_member(session, str(run.company_id), user_id)
    except Exception:
        logger.exception("Resource channel authorization failed for %s", channel)
        return False
    return False


async def _authorize_canvas_channel(channel: str, user_payload: dict) -> bool:
    """Authorize a ``canvas:{id}`` subscription against the canvas's owner (#17020).

    The same rule ``api/canvas.py`` applies to every REST route on the resource:
    ``canvas.user_id == caller``. Asked here rather than re-derived, so the
    socket and the REST surface cannot drift into disagreeing about who may see
    a canvas.

    Fails closed, per the doctrine's channel-authorization rule: an unknown
    canvas id, an unreadable store, or a raising lookup is a denial and not an
    absence of restriction. Admins bypass, as they do on the other prefixes.
    """
    if _is_admin(user_payload):
        return True
    user_id = str(user_payload.get("user_id") or user_payload.get("username") or "")
    if not user_id:
        return False
    _, _, ident = channel.partition(":")
    if not ident:
        return False
    try:
        from sqlalchemy import select

        from canvas.models import Canvas
        from user_management.database import get_async_session_factory

        async with get_async_session_factory()() as session:
            canvas = (await session.execute(select(Canvas).where(Canvas.id == ident))).scalar_one_or_none()
            if canvas is None:
                return False
            return str(canvas.user_id) == user_id
    except Exception:
        logger.exception("Canvas channel authorization failed for %s", channel)
        return False


async def _authorize_channel(channel: str, user_payload: dict | None) -> bool:
    """Single authorization rule for a channel, shared by subscribe and command.

    #14824: commands must not be able to reach a channel the caller could not
    subscribe to. Deriving both from this one function is what keeps the two
    paths from drifting — a second copy of the rules is how one of them ends up
    weaker than the other.
    """
    if channel.startswith("mcp:"):  # before the next line: an unknown channel is refused for every caller
        from api.mcp_channel_access import may_follow_mcp_channel

        return await may_follow_mcp_channel(channel, user_payload)
    if not user_payload:
        return True
    if channel.startswith("agent:"):
        claimed_id = channel.split(":", 1)[1]
        user_id = str(user_payload.get("user_id", ""))
        username = user_payload.get("username", "")
        is_admin = _is_admin(user_payload)
        return is_admin or claimed_id in (user_id, username)
    if channel.startswith("company:") or channel.startswith("board:"):
        return await _authorize_llc_channel(channel, user_payload)
    if channel.startswith("session:") or channel.startswith("chat:"):
        return await _authorize_conversation_channel(channel, user_payload)
    if channel.startswith("workflow:") or channel.startswith("heartbeat:") or channel.startswith("task:"):
        return await _authorize_resource_channel(channel, user_payload)
    if channel.startswith("canvas:"):
        return await _authorize_canvas_channel(channel, user_payload)
    # ``global`` is the shared broadcast channel: every authenticated client is
    # meant to see it, so nothing tenant-scoped may be published to it.
    #
    # #17354: that used to read "and it carries no per-tenant payload of its
    # own", asserted as a property. It was not one -- ``api/workflow.py`` put
    # seven publishes here carrying an operator's ``user_input``, a workflow's
    # ``user_message``, step descriptions and error text, so every signed-in
    # client received them. Those are now on ``workflow:{id}``, which the
    # resolver below gates on ``view`` permission. The sentence is a REQUIREMENT
    # on publishers, partly enforced by
    # ``repo_tests/global_channel_carries_no_tenant_payload_17354_test.py`` --
    # a comment cannot hold an invariant that seven call sites can break.
    #
    # "Partly" is the honest word and #17363 is why it is here: the guard reads
    # LITERAL payloads only, so seven publishes that pass a variable are counted
    # and not inspected; eleven pre-existing sites carrying a ``task_id`` or
    # ``workflow_id`` are baselined rather than fixed; and the requirement holds
    # for the SEVEN keys in its ``_TENANT_KEYS``, not for everything private.
    # So this channel is best read as: a new publisher must not put tenant
    # content here, and what is already here is a recorded debt (#17373), not a
    # clean bill. Anything owner-specific belongs on ``chat:``/``session:``
    # (owner-checked) or ``agent:``/``task:`` (self- or admin-checked) instead.
    if channel == "global":
        return True
    # #23560: any signed-in socket may listen; each event is cut to what its user may read as it is sent.
    if channel == KNOWLEDGE_CHANGES_CHANNEL:
        return True
    # Everything else is DENIED.  This used to `return True`, which was
    # survivable while the socket was subscribe-only — every valid prefix above
    # has an explicit rule, so nothing reached data unchecked. It stopped being
    # survivable when ``dispatch_command`` started using this same function as
    # the only gate on a *write* path: a handler registered for a new prefix
    # (``research:``, ``operation:``, ...) would have been reachable by any
    # connected client with no check at all. Defaulting to deny means a new
    # channel type is inert until someone writes its rule, which is the failure
    # direction we want.
    logger.warning("Denying unrecognised channel prefix: %s", channel)
    return False


async def _handle_command(
    ws: WebSocket,
    channel: str,
    command: str,
    payload: dict,
    user_payload: dict | None,
) -> None:
    """Route one client command to the handler registered for its channel (#14824)."""
    try:
        result = await dispatch_command(channel, command, payload, user_payload, _authorize_channel)
    except CommandRefused as refusal:
        await _send_error(ws, refusal.reason)
        return
    await ws.send_json(
        {
            "type": "command_result",
            "channel": channel,
            "command": command,
            "result": result or {},
        }
    )


async def _handle_subscribe(
    ws: WebSocket,
    channel: str,
    user_payload: dict | None,
    last_event_id: int = 0,
) -> None:
    """Process a subscribe action, optionally replaying from ``last_event_id`` (#14818)."""
    # #14893: subscribe used to carry its own inline copy of these branches,
    # which drifted from _authorize_channel's rules within a single commit
    # (#14826 tightened the command path's unknown-prefix default to deny and
    # left this copy on the old default-allow). Sharing the one function is
    # what keeps a future authorization change from silently applying to only
    # one of the two paths again.
    if not await _authorize_channel(channel, user_payload):
        await _send_error(ws, f"Not authorized to subscribe to {channel}")
        return
    resuming = last_event_id > 0
    if resuming:  # before subscribing, so no live event gets ahead of the replay (#24508)
        get_event_bus().hold_ws(ws, channel)
    ok = await get_event_bus().subscribe_ws(ws, channel)
    if not ok:
        if resuming:
            get_event_bus().release_ws(ws, channel, 0, [])
        await _send_error(ws, f"Invalid channel: {channel}")
        return

    # #14818: subscribe first, then replay.  Doing it in this order means events
    # published *during* the replay are held and sent after it rather than falling
    # into a second gap between the replay read and the subscription taking effect.
    replayed = await _replay_missed(ws, channel, last_event_id) if resuming else 0

    await ws.send_json({"type": "subscribed", "channel": channel, "replayed": replayed})


async def _replay_missed(ws: WebSocket, channel: str, last_event_id: int) -> int:
    """Send what *ws* missed, or ``resync``; then release the held live events. Returns the number sent."""
    sent: list = []
    floor = 0
    try:
        result = await get_channel_event_stream().replay_since(channel, last_event_id)
        if result.resync_required:
            await ws.send_json({"type": "resync", "channel": channel, "reason": result.reason or "unknown"})
        else:
            for message in result.events:
                await ws.send_json(message)
            sent, floor = result.events, result.floor
    finally:
        get_event_bus().release_ws(ws, channel, floor, sent)
    return len(sent)


async def _handle_unsubscribe(ws: WebSocket, channel: str) -> None:
    """Process an unsubscribe action from the client."""
    await get_event_bus().unsubscribe_ws(ws, channel)
    await ws.send_json({"type": "unsubscribed", "channel": channel})


async def _handle_message(ws: WebSocket, raw: str, user_payload: dict | None) -> None:
    """Parse and dispatch one incoming message."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        await _send_error(ws, "Invalid JSON")
        return
    action = data.get("action")
    if action == "subscribe":
        await _handle_subscribe(
            ws,
            data.get("channel", ""),
            user_payload,
            _coerce_last_event_id(data.get("last_event_id")),
        )
    elif action == "unsubscribe":
        await _handle_unsubscribe(ws, data.get("channel", ""))
    elif action == "command":
        await _handle_command(
            ws,
            data.get("channel", ""),
            data.get("command", ""),
            data.get("payload") or {},
            user_payload,
        )
    elif action == "ping":
        await ws.send_json({"type": "pong"})
    else:
        logger.debug("Unknown live-events action: %s", action)


async def _keepalive_loop(ws: WebSocket, stop_event: asyncio.Event) -> None:
    """Send periodic pings; terminate when stop_event is set."""
    while not stop_event.is_set():
        await asyncio.sleep(_PING_INTERVAL)
        if stop_event.is_set() or ws.client_state != WebSocketState.CONNECTED:
            break
        try:
            await ws.send_json({"type": "ping"})
        except Exception as exc:
            logger.debug("Keepalive send failed: %s", exc)
            break


@router.websocket("/ws/live")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="live_events_websocket",
    error_code_prefix="LIVE_EVENTS",
)
async def live_events_endpoint(websocket: WebSocket):
    """WebSocket endpoint for scoped real-time event streaming (#1408)."""
    # #23205: with auth off an anonymous socket is admitted, so a same-origin match alone must not be enough then
    if not await enforce_ws_origin(websocket, same_origin=_auth_required()):
        return
    # #9963: use the canonical WS auth (JWT) — the local
    # raw-JWT check was too strict and rejected valid deployments.
    from auth_middleware import authenticate_websocket
    from autobot_shared.websocket_subprotocol import accept_websocket

    user_payload: dict | None = await authenticate_websocket(websocket)
    if _auth_required() and user_payload is None:
        # accept() before close(4001) so clients see a clean close frame
        # instead of a handshake 403 (project WS rule).
        await accept_websocket(websocket)
        await websocket.close(code=4001, reason="Unauthorized")
        logger.info("Live events WebSocket rejected: invalid token")
        return
    if user_payload is not None:  # #21997: the connection's active company, resolved once, as on HTTP
        company = await connection_company(websocket, user_payload)
        if company is None:
            return
        user_payload = {**user_payload, ACTIVE_COMPANY_KEY: company.active}
    # #23560: who filtered channels deliver to; with auth off the anonymous socket reads as HTTP does there
    websocket.state.live_principal = user_payload or _principal_without_sign_in(websocket)
    await accept_websocket(websocket)
    logger.info(
        "Live events WebSocket connected: %s (user=%s)",
        websocket.client,
        user_payload.get("username") if user_payload else "anon",
    )
    await websocket.send_json(
        {
            "type": "connection_established",
            "message": "Connected. Send subscribe actions to receive events.",
        }
    )
    stop_event = asyncio.Event()
    keepalive_task = asyncio.create_task(_keepalive_loop(websocket, stop_event))
    try:
        while websocket.client_state == WebSocketState.CONNECTED:
            try:
                raw = await websocket.receive_text()
            except PEER_CLOSED_ERRORS as disconnect:
                log_client_disconnect(logger, disconnect, "live_events_endpoint")
                break
            except Exception as exc:
                if is_client_disconnect(exc, on_send=True, websocket=websocket):
                    log_client_disconnect(logger, exc, "live_events_endpoint")
                else:
                    logger.error("Live events WebSocket receive error: %s", exc)
                break
            await _handle_message(websocket, raw, user_payload)
    finally:
        stop_event.set()
        keepalive_task.cancel()
        try:
            await keepalive_task
        except asyncio.CancelledError:
            pass
        await get_event_bus().remove_client(websocket)
        logger.info("Live events WebSocket connection cleaned up")
