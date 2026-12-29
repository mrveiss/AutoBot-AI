# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The guarded transport of the HTTP client MCP bridge (#17827), split out of ``http_client_mcp.py``.

Every redirect hop goes through the shared guarded fetch; this module adapts it to the bridge (request body
kwargs, the in-flight counter). The caller passes its allowlist as ``hop_check``. One limit is added here: a
request made with a chat's run token reaches no internal destination on any hop (#22474), while a signed-in
administrator keeps the allowlist's internal hosts.
"""

from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import partial
from typing import Any, AsyncIterator, Dict
from urllib.parse import urlsplit

import aiohttp
from fastapi import Request
from yarl import URL

from autobot_shared.egress_allowlist import internal_origins, strict_origin
from autobot_shared.http_client import get_http_client
from autobot_shared.security.ssrf_guard import HopCheck, SSRFError, pinned_request_with_redirects
from constants.network_constants import NetworkConstants
from services.mcp_admin_access import run_token_principal
from type_defs.common import JSONObject
from utils.catalog_http_exceptions import raise_auth_error

_CHAT_RUN: ContextVar[bool] = ContextVar("http_client_chat_run", default=False)

#: The bridge allowlist's own infrastructure entries, refused to a chat by name whatever address they have.
_FLEET_HOSTS = frozenset(
    {
        NetworkConstants.LOCALHOST_NAME,
        NetworkConstants.LOCALHOST_IP,
        NetworkConstants.MAIN_MACHINE_IP,
        NetworkConstants.FRONTEND_VM_IP,
        NetworkConstants.NPU_WORKER_VM_IP,
        NetworkConstants.REDIS_VM_IP,
        NetworkConstants.AI_STACK_VM_IP,
        NetworkConstants.BROWSER_VM_IP,
    }
)


async def mark_run_caller(request: Request) -> None:
    """Router dependency, after the admin gate: whether this request carries a chat's run token.

    Read from the token itself, not from how the gate admitted the request: with authentication off the gate
    admits without looking at it. For the same reason a Bearer token that is neither a valid run token nor a
    valid sign-in token is refused here, rather than counted as an administrator's.
    """
    from auth_middleware import get_auth_middleware  # noqa: PLC0415  (the sign-in token check)

    chat_run = await run_token_principal(request) is not None
    _CHAT_RUN.set(chat_run)
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme == "Bearer" and token and not chat_run and get_auth_middleware().verify_jwt_token(token) is None:
        raise_auth_error("AUTH_0002")


async def _outside_only(url: str, *, allowlist: HopCheck) -> None:
    """The hop check of a chat's request: *allowlist*, then no internal host on any port.

    Private, loopback and link-local addresses are refused by the pinned public-only connection itself.
    """
    await allowlist(url)
    host = (urlsplit(url).hostname or "").rstrip(".")
    internal = _FLEET_HOSTS | {urlsplit(origin).hostname for origin in await internal_origins()}
    if strict_origin(url) is None or host in internal:
        raise SSRFError("an internal destination is not reachable from a chat")


def build_body_kwargs(json_body: JSONObject | None, form_data: Dict[str, str] | None) -> Dict[str, Any]:
    """The ``json=``/``data=`` kwargs for the request, if any (#17827: the guarded fetch owns the rest)."""
    body_kwargs: Dict[str, Any] = {}
    if json_body:
        body_kwargs["json"] = json_body
    if form_data:
        body_kwargs["data"] = form_data
    return body_kwargs


def prepare_request_target(
    headers: Dict[str, str] | None, url: str, params: Dict[str, str] | None
) -> tuple[Dict[str, str], str]:
    """The request headers (default User-Agent added) and the target URL with ``params`` merged in."""
    request_headers = headers or {}
    if "User-Agent" not in request_headers:
        request_headers["User-Agent"] = "AutoBot-HTTP-Client/1.0"

    # encoded=True: the URL is already percent-encoded, so yarl must not re-quote it (the allowlist check
    # and the connection then see the same bytes).
    target = str(URL(url, encoded=True).update_query(params)) if params else url
    return request_headers, target


@asynccontextmanager
async def guarded_request(
    method: str,
    target: str,
    headers: Dict[str, str],
    timeout: int,
    body_kwargs: Dict[str, Any],
    *,
    hop_check: HopCheck,
    max_redirects: int,
) -> AsyncIterator[aiohttp.ClientResponse]:
    """The guarded fetch (#17827: every hop re-checked), counted in-flight so a pool resize cannot close it (#12119)."""
    chat_run = _CHAT_RUN.get()
    if chat_run:
        hop_check = partial(_outside_only, allowlist=hop_check)
    http_client = get_http_client()
    await http_client.increment_active()
    try:
        async with pinned_request_with_redirects(
            method,
            target,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
            max_redirects=max_redirects,
            ssl=True,  # Enforce SSL verification
            hop_check=hop_check,
            trust_internal=not chat_run,
            body=body_kwargs,
        ) as response:
            yield response
    finally:
        await http_client.decrement_active()
