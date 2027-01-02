# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The company a caller is acting in, and the refusal of a chat that belongs to another one (#21997).

The active company is the one every Company OS route already uses (``docs/llc/tenant-context.md``): the
``X-Organization-Id`` header the top-bar switcher sends (``fetchWithAuth.ts``), else the ``company_id`` query
parameter (a browser WebSocket cannot set a header, so it names its company there), else the JWT ``org_id`` claim.
A malformed header is not a name: it falls through to the query (``security.named_company``, the one definition). A
header naming a company the caller is not a member of is refused, exactly as ``get_tenant_context`` refuses it;
a platform admin may name any. A service principal, or a caller with no identity, acts in no company. Companies
are internal entities, not tenants: this scopes what a person sees and opens, it is not an isolation boundary.

With no active company nothing is refused: a chat tagged with a company is hidden from that caller's list (it is
in neither set, ``chat_history.company_scope``) but its owner can still open it by id, under the owner and share
rules alone. The owner-only rule applies and a company is not a tenant, so hiding is not denying.
"""

from __future__ import annotations

import uuid

from fastapi import HTTPException, Request, WebSocket
from starlette.datastructures import State
from starlette.requests import HTTPConnection

from autobot_shared.http_refusal import fixed_refusal
from autobot_shared.logging_manager import get_logger
from chat_history.company_scope import ActiveCompany
from module_connections import COMPANY_MEMBER_CHECK, connections
from security.named_company import COMPANY_QUERY_PARAM, ORGANIZATION_HEADER, named_company, parse_uuid
from security.session_owner_errors import SessionOwnerUnreadable

logger = get_logger(__name__)

#: The header the company switcher sends on every request (the same one ``get_tenant_context`` reads).
ACTIVE_COMPANY_HEADER = ORGANIZATION_HEADER
#: The query parameter a browser WebSocket names its company in, since it cannot set the header (the same parameter
#: ``get_tenant_context`` falls back to, after the header).
ACTIVE_COMPANY_QUERY_PARAM = COMPANY_QUERY_PARAM
_STATE_KEY = "active_company_scope"
#: The key a live connection's user payload carries its active company under, resolved once at connect.
ACTIVE_COMPANY_KEY = "active_company"


async def may_act_in_company(company_id: uuid.UUID, user: dict) -> bool:
    """Whether *user* may act in *company_id*: a platform admin, or a member of it (``company.member_check``).

    With authentication off there is no caller to hold a membership, so the answer is yes, the same as
    ``_resolve_company_scope`` (no scope, no refusal) gives every other chat route (#21997).
    """
    from api.user_management.dependencies import _is_platform_admin_claim
    from auth_middleware import get_auth_middleware
    from user_management.database import get_async_session_factory

    if user.get("auth_disabled") or not get_auth_middleware().enable_auth:
        return True
    if _is_platform_admin_claim(user):
        return True
    user_id = user.get("user_id") or user.get("id") or user.get("sub")
    is_company_member = connections.provider(COMPANY_MEMBER_CHECK)
    if not user_id or is_company_member is None:  # nothing can vouch for the membership (#23842)
        return False
    async with get_async_session_factory()() as session:
        return await is_company_member(session, company_id, str(user_id))


def _caller(request: Request) -> dict | None:
    from auth_middleware import get_auth_middleware

    return get_auth_middleware().get_user_from_request(request)


async def resolve_company_scope(request: Request, user: dict | None = None) -> ActiveCompany:
    """The caller's ``ActiveCompany``, resolved once per request; a company they may not act in is the canonical 403.

    The answer (membership check included) is kept on ``request.state``, so the several checks one request makes
    cost one lookup. It is the request's own state, not a process-wide cache.
    """
    state = getattr(request, "state", None)
    if isinstance(state, State) and hasattr(state, _STATE_KEY):
        return getattr(state, _STATE_KEY)
    scope = await _resolve_company_scope(request, user)
    if isinstance(state, State):
        setattr(state, _STATE_KEY, scope)
    return scope


async def _resolve_company_scope(request: Request, user: dict | None) -> ActiveCompany:
    user = user if user is not None else _caller(request)
    if not user or user.get("service") or user.get("auth_disabled"):
        return ActiveCompany(None)
    named = named_company(request)
    if named is None:
        return ActiveCompany(parse_uuid(user.get("org_id")))
    if not await may_act_in_company(named, user):
        logger.warning("Active company refused: caller is not a member of the company the header names")
        raise fixed_refusal(403)
    return ActiveCompany(named)


async def company_of_session(request: Request, session_id: str) -> str | None:
    """The company stored on the session (a metadata read), ``None`` when it is Unassigned or absent.

    A file that cannot be read is the canonical 503, never "Unassigned": it is not evidence of no company.
    """
    from utils.chat_utils import get_chat_history_manager

    try:
        return await get_chat_history_manager(request).get_session_company(session_id)
    except SessionOwnerUnreadable:
        raise fixed_refusal(503) from None


class OtherCompanyRefusal(HTTPException):
    """The canonical 403 for a chat of another company.

    A subclass so a route that must not reveal a chat exists (``validate_strict_hidden``) can answer it as not found.
    """

    def __init__(self) -> None:
        refusal = fixed_refusal(403)
        super().__init__(status_code=refusal.status_code, detail=refusal.detail)


def refuse_other_company(scope: ActiveCompany, stored_company: str | None, session_id: str) -> None:
    """The one company rule behind HTTP, WebSocket and import: the canonical 403 for a chat of another company.

    No active company, or an Unassigned chat, or the same company, passes. A refusal logs why (#23167): the session id
    prefix (never the whole id) and both company ids, so the bare 403 can be explained from the log.
    """
    if scope.active is not None and not scope.allows(stored_company):
        logger.warning(
            "Refused session %s...: it belongs to company %s, the requester is acting in company %s",
            str(session_id)[:8],
            stored_company,
            scope.active,
        )
        raise OtherCompanyRefusal()


async def enforce_session_company(session_id: str, request: Request, user: dict | None = None) -> None:
    """Refuse (canonical 403) a session tagged with a company other than the active one; no active company, no check."""
    scope = await resolve_company_scope(request, user)
    if scope.active is not None:
        refuse_other_company(scope, await company_of_session(request, session_id), session_id)


async def require_session_company(conn: HTTPConnection) -> None:
    """Route dependency for a router whose paths name a chat session: another company's chat is the canonical 403.

    The session is the path's ``session_id`` / ``chat_id``; a path with neither is left to its route. A chat id is
    checked before it is used: one that is not a chat session id is a 400. HTTP and WebSocket routes both take it.
    """
    from utils.chat_utils import validate_chat_session_id

    session_id = next((conn.path_params[k] for k in ("session_id", "chat_id") if k in conn.path_params), None)
    if session_id is None:
        return
    if not validate_chat_session_id(str(session_id)):
        raise HTTPException(status_code=400, detail="Invalid session ID format")
    await enforce_session_company(str(session_id), conn)  # type: ignore[arg-type]


async def connection_company(websocket: WebSocket, user: dict | None) -> ActiveCompany | None:
    """The socket's ``ActiveCompany``, resolved once at connect; None after the socket is closed 4403.

    A header naming a company the caller may not act in refuses the connection (accept, then close, so the client
    sees a close frame). No identity, or no header, is no active company.
    """
    from autobot_shared.websocket_subprotocol import accept_websocket

    try:
        return await resolve_company_scope(websocket, user)  # type: ignore[arg-type]
    except HTTPException:
        await accept_websocket(websocket)
        await websocket.close(code=4403, reason="Forbidden")
        return None


async def session_in_company(manager, session_id: str, scope: ActiveCompany) -> bool:
    """Whether *scope* may reach *session_id*: the canonical rule as a yes/no for socket and event filters.

    Silent by design: a filter drops other companies' events all the time, so only a refused request logs (#23167).
    """
    if scope.active is None:
        return True
    try:
        return scope.allows(await manager.get_session_company(session_id))
    except HTTPException:
        return False


async def creation_company_metadata(request: Request, client_metadata: dict | None, user: dict | None) -> dict:
    """``{"company_id": ...}`` a new session is stamped with, or ``{}`` for an Unassigned one.

    A chat belongs to a company only when the client names that company itself (the Company OS CEO chat). The
    active company alone never tags one (#23167, owner decision: a /chat chat is personal, never a company), so a
    chat created with no named company is Unassigned whatever header the request carries. A named company must be
    the active company, or one the caller may act in when none is active; any other is the canonical 403.
    """
    named = parse_uuid((client_metadata or {}).get("company_id"))
    if named is None:
        return {}
    scope = await resolve_company_scope(request, user)
    if scope.active is not None and str(named) != scope.active:
        raise fixed_refusal(403)
    if scope.active is None and not (user and await may_act_in_company(named, user)):
        raise fixed_refusal(403)
    return {"company_id": str(named)}


async def company_exists(company_id: uuid.UUID) -> bool:
    """Whether *company_id* is a company (the organization a Company OS company is)."""
    from user_management.database import get_async_session_factory
    from user_management.models.organization import Organization

    async with get_async_session_factory()() as session:
        return await session.get(Organization, company_id) is not None
