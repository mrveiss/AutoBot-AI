# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Canonical SSRF guard utilities for AutoBot (#6533).

Consolidates four independent SSRF implementations into a single module.
All call sites that previously had inline guards or ad-hoc DNS checks
now delegate here.

Public API
----------
- :class:`SSRFError` — raised for unsafe URLs (subclass of ValueError for
  easy HTTPException conversion at call sites)
- :func:`resolve_safe_ip` — async DNS resolution that returns a safe IP
  literal, defeating DNS-rebind TOCTOU attacks
- :func:`safe_aiohttp_resolver` — returns a pinned aiohttp AbstractResolver
  that connects to the pre-resolved IP
- :func:`fetch_safe_url` — full SSRF-safe HTTP GET: resolve → pin → fetch,
  with allow_redirects=False enforced
- :func:`pinned_request_with_redirects` — like :func:`pinned_connector` but
  follows redirects, independently re-resolving + re-pinning EACH hop, for
  callers (``web_fetch``, ``media/link/pipeline``, #13019) that genuinely
  need redirect-following and cannot accept ``allow_redirects=False``

Dependencies: stdlib, aiohttp and autobot_shared only.
"""

from __future__ import annotations

import socket
from contextlib import asynccontextmanager
from functools import partial
from typing import Any, AsyncIterator, Awaitable, Callable
from urllib.parse import urljoin, urlparse

import aiohttp
import aiohttp.abc

from autobot_shared.http_egress_guard import external_apis_disabled
from autobot_shared.plugin_attribution import require_capability
from autobot_shared.url_safety import resolve_safe_ip_async

#: As in ``http_client_manager``: a package's code needs ``network:outbound``, the base always may (#17459).
_require_outbound = partial(require_capability, "network:outbound", "send outbound HTTP")


class SSRFError(ValueError):
    """Raised when a URL fails SSRF safety checks."""


async def resolve_safe_ip(host: str) -> str:
    """Resolve *host* to a globally-routable IP literal.

    Wraps :func:`autobot_shared.url_safety.resolve_safe_ip_async` and
    re-raises ``ValueError`` as :class:`SSRFError` so callers can handle
    unsafe URLs with a single except clause.

    Raises
    ------
    SSRFError
        If the hostname resolves to a private, loopback, link-local,
        multicast, reserved, or unspecified address, or if DNS fails; or, with
        ``AUTOBOT_DISABLE_EXTERNAL_APIS`` on (#19822), always: this guard only ever
        connects to a public address, so every guarded fetch is external. It runs
        per hop (:func:`pinned_connector`), so a redirect is refused too.
    PermissionError
        If a package's code asks and it is not granted ``network:outbound``.
    """
    _require_outbound()
    if external_apis_disabled():
        raise SSRFError(f"Refusing outbound request to external host {host!r}: AUTOBOT_DISABLE_EXTERNAL_APIS is on.")
    try:
        return await resolve_safe_ip_async(host)
    except ValueError as exc:
        raise SSRFError(str(exc)) from exc


def safe_aiohttp_resolver(host: str, safe_ip: str, port: int) -> aiohttp.abc.AbstractResolver:
    """Return an aiohttp resolver that always maps *host* → *safe_ip*.

    Using this resolver for the aiohttp connector ensures the socket
    connects to the pre-verified IP rather than re-resolving the hostname,
    defeating DNS-rebind TOCTOU attacks where DNS re-resolves to a private
    address between the safety check and the actual connection.

    Parameters
    ----------
    host:
        The original hostname (preserved for TLS SNI / virtual hosting).
    safe_ip:
        The public IP returned by :func:`resolve_safe_ip`.
    port:
        The destination port (used to populate the resolver result).
    """

    class _PinnedResolver(aiohttp.abc.AbstractResolver):
        async def resolve(
            self,
            hostname: str,
            port_: int = 0,
            family: int = socket.AF_INET,
        ) -> list:
            return [
                {
                    "hostname": hostname,
                    "host": safe_ip,
                    "port": port_ or port,
                    "family": socket.AF_INET,
                    "proto": 0,
                    "flags": 0,
                }
            ]

        async def close(self) -> None:
            return None

    return _PinnedResolver()


async def pinned_connector(url: str) -> aiohttp.TCPConnector:
    """Return an aiohttp connector pinned to *url*'s pre-resolved public IP.

    Resolves the host once via :func:`resolve_safe_ip` (asserting a public
    address), then returns a :class:`aiohttp.TCPConnector` whose resolver always
    maps the host to that IP. Callers pass the connector to a ``ClientSession``
    for their outbound POST/GET so the TCP connection cannot be re-resolved to a
    private address between the safety check and the socket connect
    (DNS-rebind TOCTOU). The original hostname is preserved for TLS SNI.

    Raises
    ------
    SSRFError
        If the host is missing or resolves to a non-public address.
    """
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        raise SSRFError("URL has no hostname")
    safe_ip = await resolve_safe_ip(host)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    resolver = safe_aiohttp_resolver(host, safe_ip, port)
    return aiohttp.TCPConnector(resolver=resolver, use_dns_cache=False)


# Headers that authenticate the caller. Dropped when a redirect crosses to a
# different origin, so a 302 to an attacker-controlled *public* host cannot
# harvest them (#13624). Per-hop IP pinning already blocks redirects to private
# addresses; it does nothing about this case.
#
# This is the ONE credential-header set: ``api/http_client_mcp.py`` builds its refused-header list from it
# (#17662), so a header added here is refused on the LLM HTTP tool and dropped on a cross-origin redirect.
#
# An explicit list, deliberately not a pattern: ``*-token``/``*-key`` would also
# strip ``idempotency-key`` and ``x-correlation-id``, which are not credentials.
CREDENTIAL_HEADERS = frozenset(
    {
        # fetch-spec set
        "authorization",
        "proxy-authorization",
        "cookie",
        "cookie2",
        "set-cookie",
        # widely used provider auth headers
        "x-api-key",
        "x-internal-api-key",
        "api-key",
        "apikey",
        "x-auth-token",
        "auth-token",
        "x-auth-key",
        "x-access-token",
        "access-token",
        "x-session-token",
        "x-csrf-token",
        "x-xsrf-token",
        "private-token",
        "x-private-token",
        "job-token",
        "x-goog-api-key",
        "x-amz-security-token",
        "x-ms-client-request-id",
        "x-functions-key",
        "x-shopify-access-token",
        "x-figma-token",
        "x-airtable-api-key",
        "x-sentry-auth",
        "x-vault-token",
        "x-subscription-token",
        "x-registry-auth",
        "dd-api-key",
        "circle-token",
    }
)

# Describe a request body; meaningless once a redirect rewrites the method to
# GET, and dropped then, mirroring the fetch spec.
_BODY_HEADERS = frozenset(
    {
        "content-encoding",
        "content-language",
        "content-length",
        "content-location",
        "content-type",
        "transfer-encoding",
    }
)

_DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}


def _origin(url: str) -> tuple:
    """Scheme/host/port triple, with the scheme's default port made explicit."""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    return scheme, host, parsed.port or _DEFAULT_PORTS.get(scheme)


def _headers_for_hop(headers: dict | None, from_url: str, to_url: str, *, drop_body: bool) -> dict | None:
    """Headers to send on the next hop, minus anything it must not receive (#13624)."""
    if not headers:
        return headers
    cross_origin = _origin(from_url) != _origin(to_url)
    if not cross_origin and not drop_body:
        return headers
    kept = {}
    for name, value in headers.items():
        lowered = name.lower()
        if cross_origin and lowered in CREDENTIAL_HEADERS:
            continue
        if drop_body and lowered in _BODY_HEADERS:
            continue
        kept[name] = value
    return kept


def _method_for_hop(method: str, status: int) -> str:
    """The method the next hop uses, following the fetch spec's rewrite rules."""
    upper = method.upper()
    if status == 303 and upper != "HEAD":
        return "GET"
    if status in (301, 302) and upper == "POST":
        return "GET"
    return method


HopCheck = Callable[[str], Awaitable[None]]


async def _is_trusted_internal(url: str) -> bool:
    """True when *url*'s origin is on the operator's internal-origin allowlist (legitimately private)."""
    from autobot_shared.egress_allowlist import is_internal_origin

    return await is_internal_origin(url)


async def _open_hop_session(
    url: str, timeout: aiohttp.ClientTimeout | None, hop_check: HopCheck | None, internal_start: bool
) -> aiohttp.ClientSession:
    """Run the caller's *hop_check*, then open a session whose connector is safe for *url* (one hop).

    Only a chain that STARTED at an internal origin (*internal_start*) may reach another internal origin
    unpinned; a public hop that redirects to an internal one is pinned, so the private address is refused.
    """
    if hop_check is not None:
        await hop_check(url)
    if internal_start and await _is_trusted_internal(url):
        _require_outbound()  # a pinned hop is checked where its host is resolved
        return aiohttp.ClientSession(timeout=timeout)
    return aiohttp.ClientSession(connector=await pinned_connector(url), timeout=timeout)


async def _send_hop(
    session: aiohttp.ClientSession, method: str, url: str, headers: dict | None, body: dict | None, ssl: Any
) -> aiohttp.ClientResponse:
    """Issue ONE hop with redirects disabled; the session is closed if the request itself fails."""
    try:
        # SSRF mitigated: _open_hop_session ran the real resolve_safe_ip guard on THIS hop's URL and
        # pinned the resolved public IP (defeats DNS-rebind); redirects are disabled so every hop is
        # re-validated rather than followed by aiohttp. py/full-ssrf here is a false positive; inline
        # codeql[...] comments do NOT dismiss alerts (#12307); see .github/codeql/codeql-config.yml.
        return await session.request(method, url, headers=headers, allow_redirects=False, ssl=ssl, **(body or {}))
    except Exception:
        await session.close()
        raise


def _next_hop(
    method: str, url: str, headers: dict | None, body: dict | None, status: int, location: str
) -> tuple[str, str, dict | None, dict | None]:
    """The (url, method, headers, body) of the hop a redirect points at."""
    next_url = urljoin(url, location)
    next_method = _method_for_hop(method, status)
    next_headers = _headers_for_hop(headers, url, next_url, drop_body=next_method != method)
    return next_url, next_method, next_headers, (body if next_method == method else None)


async def _follow_to_final_hop(
    method: str,
    url: str,
    headers: dict | None,
    timeout: aiohttp.ClientTimeout | None,
    max_redirects: int,
    ssl: Any,
    hop_check: HopCheck | None,
    trust_internal: bool,
    body: dict | None,
) -> tuple[aiohttp.ClientSession, aiohttp.ClientResponse]:
    """Walk the redirect chain hop by hop; return the (session, response) of the terminal hop, still open."""
    current_url, current_method, current_headers = url, method, headers
    internal_start = trust_internal and await _is_trusted_internal(url)
    for _ in range(max_redirects + 1):
        session = await _open_hop_session(current_url, timeout, hop_check, internal_start)
        resp = await _send_hop(session, current_method, current_url, current_headers, body, ssl)
        location = resp.headers.get("Location") if 300 <= resp.status < 400 else None
        if location is None:
            return session, resp
        status = resp.status
        await resp.release()
        await session.close()
        # Trust ends at the first non-internal hop: internal -> public -> internal pins (and refuses) the last.
        internal_start = internal_start and await _is_trusted_internal(current_url)
        current_url, current_method, current_headers, body = _next_hop(
            current_method, current_url, current_headers, body, status, location
        )
    raise SSRFError(f"exceeded max_redirects={max_redirects} while fetching {url!r}")


# Notes on pinned_request_with_redirects (#13019): a single pinned connector with ``allow_redirects=True``
# would map ANY hostname to the first hop's IP, so each hop is sent with ``allow_redirects=False`` through
# its OWN pinned connector and a redirect ``Location`` is resolved and safety-checked before it is connected
# to; a private/loopback/link-local/rebound target raises SSRFError.
# *hop_check* (#17827) is awaited with EVERY hop URL, the first included, before it connects; a caller with
# its own destination policy (an allowlist) raises from it and the chain stops there. With *trust_internal*
# a chain whose INITIAL URL is on the internal-origin allowlist
# (autobot_shared.egress_allowlist.is_internal_origin) may reach other internal origins without IP pinning;
# a chain that starts public gets no such trust, and every other hop is pinned.
# *body* (``json=``/``data=`` kwargs) rides every hop that keeps the method and is dropped once a redirect
# rewrites it (a 301/302 POST or 303 becomes a GET).
@asynccontextmanager
async def pinned_request_with_redirects(
    method: str,
    url: str,
    *,
    headers: dict | None = None,
    timeout: aiohttp.ClientTimeout | None = None,
    max_redirects: int = 5,
    ssl: Any = None,
    hop_check: HopCheck | None = None,
    trust_internal: bool = False,
    body: dict | None = None,
) -> AsyncIterator[aiohttp.ClientResponse]:
    """SSRF-safe request that follows redirects, re-pinning EACH hop (#13019); see the notes above.

    Yields the terminal response, body open; its session is closed when the ``async with`` exits (including
    on error). An exhausted *max_redirects* raises :class:`SSRFError`.
    """
    session, resp = await _follow_to_final_hop(
        method, url, headers, timeout, max_redirects, ssl, hop_check, trust_internal, body
    )
    try:
        yield resp
    finally:
        await session.close()


async def fetch_safe_url(
    url: str,
    *,
    timeout: float = 15.0,
    max_bytes: int = 4 * 1024 * 1024,
    headers: dict | None = None,
) -> tuple[int, bytes, str]:
    """Fetch *url* with full SSRF protection.

    Protection layers:
    1. Scheme validation — only http/https allowed.
    2. DNS resolution via :func:`resolve_safe_ip` — rejects private,
       loopback, link-local, multicast, reserved addresses.
    3. Pinned resolver via :func:`safe_aiohttp_resolver` — connector
       bypasses DNS on the actual TCP connection, defeating rebind attacks.
    4. ``allow_redirects=False`` — prevents a 301/302 to an internal IP
       from bypassing the SSRF check.
    5. ``max_bytes`` cap — prevents memory exhaustion on oversized responses.

    Parameters
    ----------
    url:
        Absolute HTTP/HTTPS URL to fetch.
    timeout:
        Total request timeout in seconds (default 15).
    max_bytes:
        Maximum response body in bytes (default 4 MB). Bodies exceeding
        this limit are silently truncated.
    headers:
        Optional request headers dict.

    Returns
    -------
    tuple[int, bytes, str]
        ``(status_code, body_bytes, content_type)``

    Raises
    ------
    SSRFError
        If the URL fails SSRF safety checks (bad scheme, private IP, etc.).
    aiohttp.ClientError
        On network / connection errors.
    """
    from urllib.parse import urlparse

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise SSRFError(f"URL scheme '{parsed.scheme}' not allowed; only http/https permitted")
    host = parsed.hostname
    if not host:
        raise SSRFError("URL has no hostname")

    safe_ip = await resolve_safe_ip(host)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    resolver = safe_aiohttp_resolver(host, safe_ip, port)
    connector = aiohttp.TCPConnector(resolver=resolver, use_dns_cache=False)
    client_timeout = aiohttp.ClientTimeout(total=timeout)

    async with aiohttp.ClientSession(
        timeout=client_timeout,
        connector=connector,
        headers=headers or {},
    ) as session:
        async with session.get(
            url, allow_redirects=False
        ) as response:  # SSRF mitigated: scheme validated, host resolved to public IP via resolve_safe_ip(), connector uses pinned resolver defeating DNS-rebind, redirects disabled (#6533)  # noqa: E501
            status = response.status
            content_type = response.headers.get("Content-Type", "")
            body = await response.content.read(max_bytes + 1)

    return status, body[:max_bytes], content_type


__all__ = [
    "SSRFError",
    "resolve_safe_ip",
    "safe_aiohttp_resolver",
    "pinned_connector",
    "pinned_request_with_redirects",
    "fetch_safe_url",
]
