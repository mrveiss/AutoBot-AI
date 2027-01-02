# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Same-origin VNC proxy for the SLM console (#22144).

The browser opens ``<prefix>/ws/vnc/{credential_id}`` on the SLM's own origin; this module relays it to
that credential's node websockify. The strict SLM CSP (``connect-src 'self'``) admits the path, and the
browser never learns a node address or the VNC password.

- **No open relay:** the client names only a ``credential_id``. Host and port come from the SLM's
  ``NodeCredential`` / ``Node`` rows (``services.vnc_proxy_target``), never from the request.
- **Authenticated before the relay:** the SLM's websocket token check runs first, then the same admin
  session + ``service.management`` permission the VNC credential routes require. The backend's service
  token is refused: it is not a person, and the credential routes refuse it too.
- **The session is checked at a fixed interval** while the relay runs, with the same checks and close codes as at
  opening. A check that cannot be read is made once more shortly after; when that fails too, the relay closes.
- **Sessions:** the route takes only the SLM's own sessions.
- **No unbounded end:** closing either side has a time limit.
- **No password in the browser:** the RFB challenge is answered here, with the credential's stored
  password, by the relay core the user backend shares (``autobot_shared.vnc_relay``).
- **Guarded egress:** the node URL passes ``assert_egress_policy`` and the connect refuses redirects
  (``ws_no_redirect.connect_no_redirect``), as every other server-chosen websocket target does.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any, Coroutine

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from websockets.exceptions import WebSocketException

from api.websocket import _authenticate_websocket_token, read_websocket_session
from autobot_shared.auth.permissions import Permission
from autobot_shared.env_utils import env_int, env_int_clamped
from autobot_shared.http_egress_guard import EgressBlockedError, assert_egress_policy
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.security.redaction import safe_log_text
from autobot_shared.vnc_relay import WebsocketsUpstream, relay_authenticated, websockify_url
from autobot_shared.vnc_rfb_auth import VncAuthError
from autobot_shared.websocket_subprotocol import accept_websocket, bearer_subprotocol_token
from autobot_shared.ws_no_redirect import connect_no_redirect
from services.auth import _permission_gate, is_admin_session
from services.database import db_service
from services.vnc_proxy_target import VncProxyTarget, resolve_vnc_proxy_target, upstream_ssl_context

logger = get_logger(__name__)

# Websocket route: nested in ``websocket_router`` (-> ``/ws/vnc/{id}``, mounted outside the router-level
# service-management dependency, which cannot run on a websocket), so ``vnc_websocket_proxy`` authenticates and
# authorizes itself, before any relay.
ws_router = APIRouter(prefix="/vnc", tags=["vnc-proxy"])

VNC_PROXY_CONNECT_TIMEOUT_S = env_int("AUTOBOT_VNC_PROXY_CONNECT_TIMEOUT_S", 10)
VNC_PROXY_MAX_MESSAGE_BYTES = env_int("AUTOBOT_VNC_PROXY_MAX_MESSAGE_BYTES", 16 * 1024 * 1024)
VNC_PROXY_SESSION_CHECK_INTERVAL_S = env_int_clamped(
    "AUTOBOT_VNC_PROXY_SESSION_CHECK_INTERVAL_S", 30, min_v=1, max_v=60
)
VNC_PROXY_SESSION_CHECK_TIMEOUT_S = env_int_clamped("AUTOBOT_VNC_PROXY_SESSION_CHECK_TIMEOUT_S", 10, min_v=1, max_v=30)
VNC_PROXY_SESSION_CHECK_RETRY_DELAY_S = env_int_clamped(
    "AUTOBOT_VNC_PROXY_SESSION_CHECK_RETRY_DELAY_S", 5, min_v=1, max_v=30
)
VNC_PROXY_CLOSE_TIMEOUT_S = env_int_clamped("AUTOBOT_VNC_PROXY_CLOSE_TIMEOUT_S", 1, min_v=1, max_v=10)

_CLOSE_UNAUTHENTICATED = 4001
_CLOSE_FORBIDDEN = 4003
_CLOSE_NOT_FOUND = 4404
_CLOSE_UPSTREAM_FAILED = 1011
_CLOSE_TRY_AGAIN_LATER = 1013


async def _require_subprotocol_token(websocket: WebSocket) -> bool:
    """True when the JWT arrived in the ``bearer`` subprotocol; else close 4001 and return False.

    The shared helper also reads ``?token=``, which nginx writes to its access log. This route refuses that
    fallback so the credential never lands there; the other SLM websocket routes keep it (#22144).
    """
    if bearer_subprotocol_token(websocket):
        return True
    await accept_websocket(websocket)
    await websocket.close(code=_CLOSE_UNAUTHENTICATED, reason="Authentication required")
    return False


async def _may_use_vnc(websocket: WebSocket, payload: dict) -> bool:
    """True for an admin session that holds ``service.management``."""
    try:
        if not is_admin_session(payload):
            raise HTTPException(status_code=403)
        await _permission_gate.enforce(websocket, payload, (Permission.SERVICE_MANAGEMENT,))
    except HTTPException:
        return False
    return True


def _is_slm_session(payload: dict) -> bool:
    """True for one of the SLM's own sessions."""
    return not payload.get("authority_token") and bool(payload.get("jti"))


async def _authorize(websocket: WebSocket) -> dict | None:
    """The authenticated admin session allowed to use VNC, or ``None`` after the socket was closed.

    The token must come in the subprotocol, never the URL. ``_authenticate_websocket_token`` closes (4001) on a
    missing, invalid or expired one; a principal that is no session of the SLM's own, such as the backend's
    service token, closes 4001 too. One without the permission closes 4003.
    """
    if not await _require_subprotocol_token(websocket):
        return None
    payload = await _authenticate_websocket_token(websocket)
    if payload is None:
        return None
    if not _is_slm_session(payload):
        await accept_websocket(websocket)
        await websocket.close(code=_CLOSE_UNAUTHENTICATED, reason="Invalid or expired token")
        return None
    if not await _may_use_vnc(websocket, payload):
        await accept_websocket(websocket)
        await websocket.close(code=_CLOSE_FORBIDDEN, reason="Forbidden")
        return None
    return payload


async def _session_refusal(websocket: WebSocket) -> tuple[int, str] | None:
    """The close code and reason when the socket's session may no longer use VNC, else None.

    Raises when the session cannot be read.
    """
    try:
        payload = await read_websocket_session(bearer_subprotocol_token(websocket))
    except HTTPException as exc:
        if exc.status_code == 503:
            raise
        payload = None
    if payload is None or not _is_slm_session(payload):
        return _CLOSE_UNAUTHENTICATED, "Invalid or expired token"
    if not await _may_use_vnc(websocket, payload):
        return _CLOSE_FORBIDDEN, "Forbidden"
    return None


def _consume(task: asyncio.Task) -> None:
    """Retrieve a finished task's exception, so that an abandoned task leaves none behind."""
    if not task.cancelled():
        task.exception()


async def _within(seconds: float, work: Coroutine) -> Any:
    """The result of *work*; ``TimeoutError`` after *seconds*, without waiting for its cancellation."""
    task = asyncio.create_task(work)
    try:
        done, _ = await asyncio.wait({task}, timeout=seconds)
        if not done:
            raise TimeoutError
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            task.add_done_callback(_consume)


async def _session_withdrawn(websocket: WebSocket) -> tuple[int, str]:
    """Check the session on an interval; return the close code and reason once the relay must end."""
    failed = False
    while True:
        delay = VNC_PROXY_SESSION_CHECK_RETRY_DELAY_S if failed else VNC_PROXY_SESSION_CHECK_INTERVAL_S
        await asyncio.sleep(delay)
        try:
            refusal = await _within(VNC_PROXY_SESSION_CHECK_TIMEOUT_S, _session_refusal(websocket))
        except Exception as exc:
            logger.warning("VNC session check failed: %s", describe_failure(exc))
            if failed:
                return _CLOSE_TRY_AGAIN_LATER, "Session could not be checked"
            failed = True
            continue
        if refusal:
            return refusal
        failed = False


async def _close_browser(websocket: WebSocket, code: int, reason: str) -> None:
    """Close the browser's socket within the time limit.

    ASGI gives no access to the transport: a peer that does not take the close frame in time is left to the
    server, which closes the connection once the route returns.
    """
    with contextlib.suppress(TimeoutError, WebSocketDisconnect, RuntimeError):
        await _within(VNC_PROXY_CLOSE_TIMEOUT_S, websocket.close(code=code, reason=reason))


async def _close_upstream(conn: Any) -> None:
    """Close the node connection within the time limit; abort its transport after that, or when cancelled."""
    try:
        await _within(VNC_PROXY_CLOSE_TIMEOUT_S, conn.close())
    except (TimeoutError, asyncio.CancelledError) as exc:
        conn.transport.abort()
        if isinstance(exc, asyncio.CancelledError):
            raise


async def _resolve_target(credential_id: str) -> VncProxyTarget | None:
    """Short DB session: released before the (possibly hours-long) relay starts."""
    async with db_service.session() as db:
        return await resolve_vnc_proxy_target(db, credential_id)


async def _relay_to_node(websocket: WebSocket, target: VncProxyTarget, credential_id: str) -> None:
    """Connect to the node's websockify (egress-checked, TLS per the SLM's node policy) and relay."""
    url = websockify_url(target.base_url)
    await assert_egress_policy(url)
    # Off the event loop: it reads the CA from disk. ws:// rejects an ssl argument.
    tls = await asyncio.to_thread(upstream_ssl_context) if url.startswith("wss://") else None
    async with connect_no_redirect(
        url,
        ssl=tls,
        open_timeout=VNC_PROXY_CONNECT_TIMEOUT_S,
        max_size=VNC_PROXY_MAX_MESSAGE_BYTES,
    ) as conn:

        async def password() -> bytes:
            return target.password

        try:
            await relay_authenticated(websocket, WebsocketsUpstream(conn), credential_id, password)
        finally:
            await _close_upstream(conn)


async def _relay_while_allowed(websocket: WebSocket, target: VncProxyTarget, credential_id: str) -> None:
    """Relay until either side ends or the session check says to close; both tasks are cancelled and waited for."""
    relay = asyncio.create_task(_relay_to_node(websocket, target, credential_id))
    check = asyncio.create_task(_session_withdrawn(websocket))
    try:
        done, _ = await asyncio.wait({relay, check}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (relay, check):
            task.cancel()
            task.add_done_callback(_consume)
        # The node connection has its own limit inside the relay; this one is the backstop.
        await asyncio.wait({relay, check}, timeout=2 * VNC_PROXY_CLOSE_TIMEOUT_S)
    if check not in done:
        relay.result()  # a failed relay raises here, for the route's own close codes
        return
    code, reason = check.result()
    logger.info("VNC proxy ending on session check: credential=%s code=%s", credential_id, code)
    await _close_browser(websocket, code, reason)


@ws_router.websocket("/{credential_id}")
async def vnc_websocket_proxy(websocket: WebSocket, credential_id: str) -> None:
    """Relay the browser to the credential's node VNC, answering the RFB password challenge server-side."""
    user = await _authorize(websocket)
    if user is None:
        return
    target = await _resolve_target(credential_id)
    await accept_websocket(websocket)
    if target is None:
        # One answer for unknown, inactive and foreign ids alike: nothing to enumerate.
        await websocket.close(code=_CLOSE_NOT_FOUND, reason="VNC credential not found")
        return
    logger.info("VNC proxy opened: credential=%s user=%s", credential_id, user.get("sub"))
    try:
        await _relay_while_allowed(websocket, target, credential_id)
    except VncAuthError as exc:
        logger.error("VNC authentication failed for credential %s: %s", credential_id, safe_log_text(exc))
        await _close_browser(websocket, _CLOSE_UPSTREAM_FAILED, "VNC authentication failed")
    except (EgressBlockedError, WebSocketException, OSError, TimeoutError) as exc:
        logger.error("VNC node unreachable for credential %s: %s", credential_id, safe_log_text(exc))
        await _close_browser(websocket, _CLOSE_UPSTREAM_FAILED, "VNC server unavailable")
    except Exception as exc:
        logger.error("VNC proxy error for credential %s: %s", credential_id, describe_failure(exc))
        await _close_browser(websocket, _CLOSE_UPSTREAM_FAILED, "Internal server error")
    finally:
        logger.info("VNC proxy closed: credential=%s", credential_id)
