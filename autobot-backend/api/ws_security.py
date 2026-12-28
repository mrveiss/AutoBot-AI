# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared WebSocket security helpers.

WebSockets are exempt from the browser same-origin/CORS policy, so a malicious
page can open an authenticated socket using the victim's ambient cookies
(Cross-Site WebSocket Hijacking — CSWSH). :func:`validate_ws_origin` rejects a
cross-origin handshake: an ``Origin`` is accepted when it is the same origin as the
handshake's ``Host`` (the browser's own page, behind the edge proxy), or when it is on
the same CORS allowlist the HTTP layer uses (#23205).

Originally added inline to ``api/task_workspace_ws.py`` (#11051); extracted here
so every authenticated WS endpoint can reuse one audited implementation (#11088).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Awaitable, Callable
from urllib.parse import urlsplit

from fastapi import HTTPException, WebSocket, WebSocketException
from starlette.requests import HTTPConnection

from autobot_shared.auth.device_capabilities import DeviceCapability
from autobot_shared.auth.permissions import Permission, is_admin_role, role_has_permission
from autobot_shared.env_utils import env_flag
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.websocket_subprotocol import accept_websocket

if TYPE_CHECKING:  # pragma: no cover - typing only
    from services.device_capabilities import DeviceCapabilityDecision

logger = logging.getLogger(__name__)


_DEFAULT_PORTS = {"http": 80, "ws": 80, "https": 443, "wss": 443}
_SCHEME_FAMILY = {"http": "http", "ws": "http", "https": "https", "wss": "https"}


def _host_port(authority: str, scheme: str) -> "tuple[str, int] | None":
    """Lower-cased host and port of *authority*; a missing port is *scheme*'s default. None if unparseable or port 0."""
    try:
        parts = urlsplit(f"//{authority}")
        if parts.username is not None or parts.path or parts.query or parts.fragment or not parts.hostname:
            return None
        port = parts.port if parts.port is not None else _DEFAULT_PORTS[scheme]
        if port == 0:  # no browser page is served from port 0, so it never names an origin
            return None
        return parts.hostname, port
    except ValueError:  # bad port / malformed IPv6 literal
        return None


def _proto_agrees(scheme: str, forwarded_proto: str) -> bool:
    """True when *forwarded_proto* is absent or its first entry names the Origin *scheme*'s http/https family."""
    if not forwarded_proto.strip():
        return True
    proto = forwarded_proto.split(",")[0].strip().lower()
    return _SCHEME_FAMILY.get(proto) == _SCHEME_FAMILY[scheme]


def _is_same_origin(origin: str, host_header: str, forwarded_proto: str = "") -> bool:
    """True when *origin*'s host:port equals the handshake ``Host`` (scheme-default ports normalised).

    The edge proxy forwards ``Host $host``, which carries no port, so a non-default-port
    origin never matches and falls back to the allowlist. Because the port is gone, the
    proxy's ``X-Forwarded-Proto`` (when present) must agree with the Origin's scheme family.
    Unparseable, ``null`` or host-less values are never same-origin.
    """
    if not host_header or not host_header.strip():
        return False
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    if parts.scheme not in _DEFAULT_PORTS or parts.path or parts.query or parts.fragment:
        return False
    if not _proto_agrees(parts.scheme, forwarded_proto):
        return False
    origin_hp = _host_port(parts.netloc, parts.scheme)
    return origin_hp is not None and origin_hp == _host_port(host_header.strip(), parts.scheme)


def validate_ws_origin(websocket: WebSocket, *, same_origin: bool = True) -> None:
    """Reject cross-origin (CSWSH) WebSocket handshakes — ``Origin`` check only.

    When an ``Origin`` header is present (browser client) it MUST be the same origin as the
    handshake's ``Host`` or be on the CORS allowlist; non-browser clients (native apps,
    server-to-server, CLI) omit ``Origin`` and are not subject to CSWSH, so they are allowed
    through here. Authentication/authorisation is decided separately by each endpoint's own
    auth logic — this only closes the cross-origin hijacking vector.

    ``same_origin=False`` makes the allowlist the only way in. An endpoint that does NOT
    authenticate afterwards must pass it: a DNS-rebound page is same-origin with its own
    ``Host``, so the same-origin rule is safe only where a credential is also required (#23205).
    It is safe there because the WS credential is never ambient: :func:`_resolve_ws_user` reads a
    bearer token from the subprotocol or the query, else an ``Authorization``/``X-Session-ID``/dev
    header, never a cookie, and a browser WebSocket cannot set those headers. Allowlist-only callers:
    ``startup_websocket``, the ``process_management`` log stream (gated only by the SLM nginx
    ``auth_request``), and ``live_events`` while auth is off (``same_origin=_auth_required()``).

    Same-origin compares host:port, host lower-cased and scheme-default ports normalised; a missing,
    unparseable or ``null`` Origin/Host, port 0 or a fragment never matches. The edge nginx forwards
    ``Host $host``, which drops the port, so only default-port origins match by Host (any other port
    must be allowlisted, #23207), and ``X-Forwarded-Proto``, when present, must agree with the Origin
    scheme family. A config failure admits nothing cross-origin.

    Fail-closed: a disallowed or unresolvable ``Origin`` raises ``PermissionError``.
    Callers close the socket with policy-violation code ``1008``.
    """
    origin = websocket.headers.get("origin", "")
    if not origin:
        return  # non-browser client (no Origin) — not subject to CSWSH
    headers = websocket.headers
    if same_origin and _is_same_origin(origin, headers.get("host", ""), headers.get("x-forwarded-proto", "")):
        return  # the page's own origin: not cross-site (#23205)
    try:
        from config.manager import get_config_manager  # noqa: PLC0415

        allowed = set(get_config_manager().get_cors_origins() or [])
    except Exception:  # config unavailable → fail closed, allow nothing cross-origin
        allowed = set()
    if origin not in allowed:
        raise PermissionError(f"Cross-origin WebSocket handshake rejected: {origin}")


async def enforce_ws_origin(websocket: WebSocket, *, same_origin: bool = True) -> bool:
    """Validate the Origin and, on rejection, close the socket with ``1008``.

    Convenience wrapper for the common pattern: call before ``accept_websocket(websocket)``
    (or immediately after, per endpoint) and ``return`` when it yields ``False``.

    Returns ``True`` when the handshake origin is allowed (or absent), ``False``
    after having closed the socket for a cross-origin violation.
    """
    try:
        validate_ws_origin(websocket, same_origin=same_origin)
        return True
    except PermissionError as exc:
        logger.warning("Rejected WebSocket handshake: %s", exc)
        try:
            await websocket.close(code=1008)
        except Exception:  # already closed / handshake not completed
            pass
        return False


async def _resolve_ws_user(websocket: WebSocket) -> "dict | None":
    """Try every credential source a caller might legitimately present.

    A browser JS client cannot set arbitrary custom headers on a WebSocket
    handshake, but it can set the ``Sec-WebSocket-Protocol`` header (via the
    `WebSocket` constructor's ``protocols`` argument) and the query string --
    so the subprotocol/query-param check (:func:`auth_middleware.authenticate_websocket`,
    #16457) goes first. A non-browser or service caller may instead send an
    ``Authorization`` header, an ``X-Session-ID`` session header or a dev-mode
    header (not the internal-service key, which is not a user: #16333);
    ``get_user_from_request`` already resolves those for HTTP requests, and
    a WebSocket exposes the same ``headers`` interface
    (``authenticate_ws_admin`` relies on the same fact; no cookie is read). Trying each in turn
    is a union of the accepted checks -- more ways to prove identity, not a
    looser standard for any one of them (#11016 documents the identical
    query-only lockout for the admin workspace shell).
    """
    from auth_middleware import (  # noqa: PLC0415
        authenticate_websocket,
        resolve_human_user,
    )

    user = await authenticate_websocket(websocket)
    if user is not None:
        return user
    # #16333 (owner ruling b): the service key is not a user here; no WebSocket names a service caller.
    try:
        # #18688: the canonical resolver, so a JWT minted before a password change is refused
        # and an epoch store that cannot answer denies (fail closed) -- both read as "no user".
        return await resolve_human_user(websocket)  # type: ignore[arg-type]
    except HTTPException:
        logger.warning("WebSocket credential refused (password-change revoked or unverifiable)")
        return None


async def enforce_ws_authentication(websocket: WebSocket) -> "dict | None":
    """Authenticate a WebSocket handshake and, on failure, close with ``1008``.

    Convenience wrapper mirroring :func:`enforce_ws_origin`: call before
    ``accept_websocket(websocket)`` and ``return`` when this yields ``None``. Closing
    before ``accept()`` rejects the handshake itself rather than the socket
    accepting then tearing down mid-stream (#14959, #14960, #14991).

    Returns the authenticated user dict, or ``None`` after having closed the
    socket for a missing or invalid credential.
    """
    user = await _resolve_ws_user(websocket)
    if user is None:
        logger.warning("Rejected unauthenticated WebSocket handshake")
        try:
            await websocket.close(code=1008, reason="Authentication required")
        except Exception:  # already closed / handshake not completed
            pass
        return None
    return user


_REQUIRE_WS_AUTH_ENV = "AUTOBOT_REQUIRE_WS_AUTH"


async def authenticate_ws_admin(websocket: WebSocket) -> bool:
    """Fail-closed auth+authz for admin WS endpoints: a valid human user (JWT or
    session) AND admin role — matching the REST ``Depends(check_admin_permission)``.
    The internal service key is not an admin (#16333).

    A WebSocket exposes the same ``headers`` interface as a Request (headers, subprotocol
    and query only; no cookie is read), so the standard auth middleware resolves the caller. Any error → deny.

    Originally added inline to ``api/task_workspace_ws.py`` (#11051); extracted
    here so every admin WS endpoint reuses one audited implementation (#12178).
    """
    # Dev/test escape hatch, read per call: only 0/false/no/off allow an unauthenticated socket.
    # Unset, blank, truthy and unrecognised values all require auth.
    if not env_flag(_REQUIRE_WS_AUTH_ENV, True):
        return True
    try:
        from auth_middleware import (  # noqa: PLC0415
            resolve_human_user,
        )

        # #16333 (owner ruling b): the service key is not an admin; a human admin's session is required.
        user = await resolve_human_user(websocket)  # type: ignore[arg-type]  # #18688: revocation enforced
        if not user:
            return False
        return is_admin_role(user.get("role"))
    except HTTPException:  # revoked JWT (401), epoch store down (503), device token (403)
        logger.warning("WS admin auth refused (password-change revoked or unverifiable) -- denying")
        return False
    except Exception as exc:
        logger.warning("WS admin auth error — denying: %s", describe_failure(exc))
        return False


async def enforce_ws_admin(websocket: WebSocket) -> bool:
    """Enforce admin auth and, on rejection, accept then close with ``4001``.

    Call before the endpoint's own ``accept_websocket(websocket)`` and ``return`` when
    this yields ``False``. On rejection this accepts the handshake itself so
    the client receives a real WS close frame (code + reason) instead of an
    HTTP 403 that's indistinguishable from a missing route (#12366 — matches
    ``live_events.py``'s accept-then-close convention).

    Returns ``True`` when the caller is an authenticated admin (or WS auth is
    disabled for dev/test), ``False`` after having accepted then closed the
    socket ``4001``.
    """
    if await authenticate_ws_admin(websocket):
        return True
    try:
        await accept_websocket(websocket)
        await websocket.close(code=4001, reason="Authentication required (admin)")
    except Exception:  # already closed / handshake not completed
        pass
    return False


async def _resolve_ws_device_credential(websocket: WebSocket) -> "dict | None":
    """Resolve a paired-device credential from the handshake, or ``None`` (#14964).

    A device JWT travels in the ``Authorization`` header, which a browser
    cannot set on a WebSocket handshake but a native paired app can. Validation
    is the canonical one (``auth_middleware._extract_user_from_device_jwt`` →
    ``services.device_jwt.validate_device_jwt``): signature, audience, expiry,
    device still paired and not revoked. This adds no new way to prove
    identity — it only lets the capability gate below see a credential that
    would otherwise have been refused as merely "unauthenticated".
    """
    from auth_middleware import get_auth_middleware  # noqa: PLC0415

    try:
        credential = await get_auth_middleware()._extract_user_from_device_jwt(websocket)  # type: ignore[arg-type]
    except Exception as exc:
        # A resolution failure is a handshake with no device credential, never
        # an exception escaping into the endpoint's error boundary -- there it
        # would become a 500 and leave the socket hanging instead of refused.
        logger.warning(
            "Device credential resolution failed (%s) — treating handshake as credential-less", describe_failure(exc)
        )
        return None
    return credential if isinstance(credential, dict) else None


async def enforce_ws_remote_control_auth(
    websocket: WebSocket,
    *required: "DeviceCapability",
) -> "dict | None":
    """Authenticate a remote-control handshake, capability-scoping device credentials (#14964).

    A handshake carrying no device credential is delegated verbatim to
    :func:`enforce_ws_authentication` — nothing changes for a user, session or
    service caller. A *paired-device* credential must additionally hold every
    capability in ``required``, asserted positively against its own grant set.
    It is never granted by fall-through: an empty ``required``, an unreadable
    grant set, an unapproved or revoked credential, and a capability the
    platform does not define all refuse.

    The device credential is examined first on purpose. A caller presenting
    both a device JWT and a user credential is held to the stricter of the two
    standards, the same way ``services/feature_flags.combine_enforcement_modes``
    resolves a global mode against a per-endpoint override.

    Revocation and grant changes take effect on the **next** handshake: this
    runs once, before ``accept()``. A socket already open is not
    re-authenticated and stays up until it closes or the process ends.

    Returns the authenticated credential's user dict, or ``None`` after having
    closed the socket with ``1008``.
    """
    device_user = await _resolve_ws_device_credential(websocket)
    if device_user is None:
        # No device credential presented — the ordinary path, unchanged.
        return await enforce_ws_authentication(websocket)
    refusal = await _device_refusal(device_user, required)
    if refusal is None:
        return device_user
    await _close_policy(websocket, refusal)
    return None


async def _device_refusal(device_user: dict, required: "tuple[DeviceCapability, ...]") -> "str | None":
    """Why this paired device may not open the socket, logged, or ``None`` when it holds every capability."""
    from services.device_capabilities import evaluate_device_capabilities  # noqa: PLC0415

    device_id = str(device_user.get("device_id", ""))
    decision = (
        await evaluate_device_capabilities(device_id, required) if required else _no_capability_requested(device_id)
    )
    if decision.granted:
        logger.info(
            "Device credential admitted to remote-control surface: device=%s capabilities=%s",
            device_id,
            ",".join(sorted(c.value for c in required)),
        )
        return None

    logger.warning(
        "Rejected device credential on remote-control surface: device=%s reason=%s",
        device_id,
        decision.describe(),
    )
    return f"Device capability denied ({decision.describe()})"


def _no_capability_requested(device_id: str) -> "DeviceCapabilityDecision":
    """An enforcement point that names no capability gets a refusal, not a pass.

    Calling the gate with an empty requirement set is a wiring mistake, and the
    only safe reading of "this credential must hold nothing in particular" on a
    full-control surface is that it holds nothing.
    """
    from services.device_capabilities import (  # noqa: PLC0415
        REASON_MISSING_CAPABILITY,
        DeviceCapabilityDecision,
    )

    logger.error("Remote-control capability gate invoked with no required capability (device=%s)", device_id)
    return DeviceCapabilityDecision(granted=False, reason=REASON_MISSING_CAPABILITY)


async def _close_policy(websocket: WebSocket, reason: str) -> None:
    """Close a handshake with policy-violation ``1008``, tolerating an already-closed socket."""
    try:
        await websocket.close(code=1008, reason=reason)
    except Exception:  # already closed / handshake not completed
        pass


async def enforce_ws_terminal_auth(websocket: WebSocket) -> "dict | None":
    """The terminal surface's guard: a device credential must hold ``terminal``."""
    return await enforce_ws_remote_control_auth(websocket, DeviceCapability.TERMINAL)


async def enforce_ws_desktop_auth(websocket: WebSocket) -> "dict | None":
    """The desktop surface's guard: a device credential must hold BOTH desktop capabilities.

    The RFB proxy carries framebuffer and input on one stream —
    ``autobot_shared.vnc_relay.forward_client_to_upstream`` forwards the client's KeyEvent and
    PointerEvent frames verbatim — so opening that socket grants input as
    inseparably as it grants view. Requiring view alone would be a view-only
    grant that is not view-only. Separating the two needs RFB message-level
    filtering on the client->server direction, which this does not attempt.

    Named per surface rather than per capability so the surface->capability
    mapping lives in one readable place: an endpoint asks for "the desktop
    guard" and cannot understate what its own socket hands out.

    #17054: the capability requirement above applies to a *paired device*. An
    ordinary browser session presents no device credential, so
    ``enforce_ws_remote_control_auth`` delegated it to
    :func:`enforce_ws_authentication`, which asks only "is this somebody" -- and
    any signed-in account, whatever its role, got full view AND input of the
    managed desktop. The capability names were in the signature the whole time
    and never reached the path most callers take.

    A user credential now has to hold ``mcp.desktop.control`` for its role.
    ``control`` rather than ``read`` because of the paragraph above: this socket
    cannot grant view without input, so the weaker permission would be a
    view-only grant that is not view-only.

    Answered through ``role_has_permission``, the canonical source, and NOT
    through ``is_admin_role``. #13854 deliberately removed the administrative
    short-circuit from that function because it made a predicate the most
    permissive permission source in the system; re-adding it here would reverse
    that ruling one call site at a time. Superadmin is admitted because
    ``ROLE_PERMISSIONS[Role.SUPERADMIN]`` is derived from admin's set (#19125,
    owner decision 2026-10-21), so it holds ``mcp.desktop.control`` like admin
    and ``operator`` -- never through a bypass here.
    """
    user = await enforce_ws_remote_control_auth(
        websocket,
        DeviceCapability.DESKTOP_VIEW,
        DeviceCapability.DESKTOP_INPUT,
    )
    if user is None:
        return None
    refusal = _role_refusal(user, Permission.MCP_DESKTOP_CONTROL)
    if refusal is None:
        return user
    await _close_policy(websocket, refusal)
    return None


def _role_refusal(user: dict, permission: Permission) -> "str | None":
    """Why this caller's role may not open the socket, logged, or ``None`` when it holds *permission*.

    A paired device already passed the capability gate against its own grant set; no role check applies to it (#15146).
    """
    if user.get("device_id") or role_has_permission(user.get("role"), permission):
        return None
    logger.warning(
        "WebSocket denied: role %r lacks %s (user=%s)",
        user.get("role"),
        permission.value,
        user.get("username") or user.get("user_id"),
    )
    return f"The {permission.value} permission is required"


async def _guard_refusal(
    websocket: WebSocket, required: "tuple[DeviceCapability, ...]", permission: "Permission | None"
) -> "str | None":
    """Why the handshake is refused, or ``None``: the origin, then who calls, then what the caller may do."""
    try:
        validate_ws_origin(websocket)
    except PermissionError as exc:
        logger.warning("Rejected WebSocket handshake: %s", exc)
        return "Origin not allowed"
    device_user = await _resolve_ws_device_credential(websocket)
    if device_user is not None:
        return await _device_refusal(device_user, required)
    user = await _resolve_ws_user(websocket)
    if user is None:
        logger.warning("Rejected unauthenticated WebSocket handshake")
        return "Authentication required"
    return _role_refusal(user, permission) if permission is not None else None


def ws_guard(
    *required: DeviceCapability, permission: "Permission | None" = None
) -> "Callable[[HTTPConnection], Awaitable[None]]":
    """A dependency for ``APIRouter(dependencies=[Depends(...)])`` that guards every WebSocket route on it (#14963).

    A route added later is covered without its author writing a check. A paired device needs every capability in
    *required* (none named: no device gets in), a user needs *permission* if one is named. The refusal is raised before
    the handler runs, so before ``accept()``, and an error on the way is a refusal. Checks that need the route's own
    parameters, such as who owns a session, stay in the route.

    HTTP routes on the same router pass: they carry their own dependency, and this one is no gate for them.
    """

    async def guard(connection: HTTPConnection) -> None:
        if not isinstance(connection, WebSocket):
            return
        try:
            refusal = await _guard_refusal(connection, required, permission)
        except Exception as exc:
            logger.warning("WebSocket guard error, refusing: %s", describe_failure(exc))
            refusal = "Authentication required"
        if refusal is not None:
            raise WebSocketException(code=1008, reason=refusal)

    return guard


require_ws_terminal = ws_guard(DeviceCapability.TERMINAL)
require_ws_desktop = ws_guard(
    DeviceCapability.DESKTOP_VIEW, DeviceCapability.DESKTOP_INPUT, permission=Permission.MCP_DESKTOP_CONTROL
)


async def open_authenticated_ws(
    websocket: WebSocket,
    *,
    admin: bool = False,
    allow: "Callable[[dict], Awaitable[bool]] | None" = None,
) -> "dict | None":
    """Origin, authentication, an optional admin or per-endpoint check, then accept (#17009).

    The one call a WebSocket endpoint makes before serving. It replaces the
    ``enforce_ws_origin`` + bare ``accept()`` pair that nine endpoints used, which
    checked the Origin header only and so let any client that sends none straight
    in (#17009). Authentication tries every credential source
    (:func:`enforce_ws_authentication`), including the ``bearer`` subprotocol
    that :func:`authenticate_ws_admin` does not read. ``allow`` is an endpoint's
    own authorization of the authenticated caller, e.g. owning the session it names.

    Returns the caller, or ``None`` after closing the handshake: ``1008`` for no
    credential, a non-admin on an ``admin`` endpoint, or a refused ``allow``.
    """
    if not await enforce_ws_origin(websocket):
        return None
    user = await enforce_ws_authentication(websocket)
    if user is None:
        return None
    if admin and not is_admin_role(user.get("role")):
        logger.warning("Rejected non-admin %s on an admin WebSocket", user.get("username"))
        await _close_policy(websocket, "Admin role required")
        return None
    if allow is not None and not await _allowed(allow, user):
        logger.warning("Rejected %s: not authorized for this WebSocket resource", user.get("username"))
        await _close_policy(websocket, "Not authorized for this resource")
        return None
    await accept_websocket(websocket)
    return user


async def _allowed(allow: "Callable[[dict], Awaitable[bool]]", user: dict) -> bool:
    """Run an endpoint's authorization check; an error in it refuses, logged, never an unhandled drop."""
    try:
        return bool(await allow(user))
    except Exception as exc:
        failure = describe_failure(exc)
        logger.error("WebSocket authorization check failed for %s; refusing: %s", user.get("username"), failure)
        return False


async def owns_chat_session(websocket: WebSocket, session_id: str, user: dict) -> bool:
    """Whether *user* owns chat session *session_id*, or is an admin (#17009).

    Strict, unlike the flag-degradable ``validate_session_ownership`` HTTP
    dependency: a socket that drives a PTY must never fall back to log-only. The
    owner is the Redis ownership key, else the session file's durable owner
    (#14018). A session with no recorded owner belongs to no one but an admin, and so
    does one whose file exists but cannot be read (``SessionOwnerUnreadable``): the
    owner is unknown, so it is not the caller.
    """
    if not await in_active_company(websocket, session_id, user):
        return False  # before the admin pass, as on HTTP: an administrator is bound by the active company too
    if is_admin_role(user.get("role")):
        return True
    from autobot_shared.redis_client import get_redis_client  # noqa: PLC0415
    from security.session_ownership import SessionOwnershipValidator  # noqa: PLC0415

    owner = await SessionOwnershipValidator(
        await get_redis_client(async_client=True, database="main")
    ).get_session_owner(session_id)
    if owner is None:
        owner = await _durable_session_owner(websocket, session_id)
    return bool(owner) and owner == user.get("username")


async def in_active_company(websocket: WebSocket, session_id: str, user: dict) -> bool:
    """False for a chat of a company other than the socket's active one: the HTTP rule, one core (#21997)."""
    from security.session_company import enforce_session_company  # noqa: PLC0415

    try:
        await enforce_session_company(session_id, websocket, user)
    except HTTPException:
        return False
    return True


async def _durable_session_owner(websocket: WebSocket, session_id: str) -> "str | None":
    """The session file's owner, or None when it records none or cannot be read."""
    from security.session_owner_errors import SessionOwnerUnreadable  # noqa: PLC0415
    from utils.chat_utils import get_chat_history_manager  # noqa: PLC0415

    manager = get_chat_history_manager(websocket)
    if manager is None:
        return None
    try:
        return await manager.get_session_owner(session_id)
    except SessionOwnerUnreadable:
        logger.warning("Owner of session %s... is unreadable; treating it as unowned", session_id[:8])
        return None
