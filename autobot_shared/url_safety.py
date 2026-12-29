# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SSRF (Server-Side Request Forgery) guards for URL safety checks.

Extracted from ``autobot-backend/media/link/pipeline.py`` (#7477) so that
``web_fetch.fetcher`` can call the SSRF check directly instead of reaching
into ``LinkPipeline`` via a ``__new__`` hack + lazy import (which was the
last leg of the ``pipeline.py ↔ fetcher.py`` circular dependency).

Consolidated per #6533: ``marketplace_sources._resolve_safe_ip`` and
``services/url_validator.URLValidator.is_safe_url`` both reimplemented the
same RFC-range checks; they now delegate here.

The functions here are pure-Python — only stdlib (``ipaddress``, ``socket``,
``asyncio``, ``urllib.parse``) — and have zero autobot-* dependencies, so
they're safely importable from any layer.

Public API
----------
- :func:`is_public_url` — sync DNS-resolving check
- :func:`is_public_url_async` — async wrapper that runs the blocking
  ``getaddrinfo`` in the default executor
- :func:`resolve_safe_ip_async` — async DNS resolution that *returns* the
  safe IP literal, enabling callers to connect directly to the resolved
  address (defeats DNS-rebind TOCTOU attacks)

The ``LinkPipeline._is_public_url`` / ``_is_public_url_async`` methods are
preserved as backward-compat thin wrappers that delegate here.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import os
import socket
from collections.abc import Awaitable, Callable, Collection
from urllib.parse import urlparse

from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER, redact_url_userinfo

# ---------------------------------------------------------------------------
# OAuth provider allowlist — single source of truth for SSRF-safe OAuth hosts.
# Shared by api/provider_auth.py and llm_shared/provider_auth.py so neither
# duplicates the list.  Override at runtime via AUTOBOT_PROVIDER_OAUTH_ALLOWED_HOSTS.
# ---------------------------------------------------------------------------

_DEFAULT_OAUTH_ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "accounts.google.com",
        "oauth2.googleapis.com",
        "github.com",
        "api.github.com",
        "huggingface.co",
        "login.microsoftonline.com",
        "api.openai.com",
        "auth.openai.com",
        "api.anthropic.com",
        "api.mistral.ai",
    }
)


def get_oauth_allowed_hosts() -> frozenset[str]:
    """Return the OAuth provider SSRF allowlist.

    Uses AUTOBOT_PROVIDER_OAUTH_ALLOWED_HOSTS (comma-separated hostnames) when
    set and non-empty; falls back to ``_DEFAULT_OAUTH_ALLOWED_HOSTS`` otherwise.
    Evaluated at call time so runtime env-var changes are reflected without restart.
    """
    raw = os.environ.get("AUTOBOT_PROVIDER_OAUTH_ALLOWED_HOSTS", "")
    if raw.strip():
        return frozenset(h.strip().lower() for h in raw.split(",") if h.strip())
    return _DEFAULT_OAUTH_ALLOWED_HOSTS


# TLDs that are never public — rejected before DNS resolution.
_PRIVATE_TLDS = (".onion", ".internal", ".local", ".localhost", ".lan", ".home", ".corp")

# IPv6 Unique Local Address block — ``ipaddress.is_private`` already covers
# this on modern Python, but we check explicitly as defence-in-depth.
_IPV6_ULA = ipaddress.ip_network("fc00::/7")

# Short DNS timeout to prevent the SSRF check itself from becoming a DoS vector.
_DNS_TIMEOUT_SECONDS = 2.0


# Never a legitimate egress target, even with the private-network opt-in (#13625).
# ``is_private`` covers most of these on modern CPython, which is exactly the
# problem: inheriting it wholesale let the opt-in re-open them.
_NEVER_ROUTABLE = (
    ipaddress.ip_network("0.0.0.0/8"),  # "this network" — 0.1.2.3 is not 0.0.0.0
    ipaddress.ip_network("192.0.0.0/29"),  # IETF protocol assignments
    ipaddress.ip_network("198.18.0.0/15"),  # benchmarking
    ipaddress.ip_network("2002::/16"),  # 6to4 — 2002:7f00:1::1 embeds 127.0.0.1
    ipaddress.ip_network("64:ff9b:1::/48"),  # RFC 8215 local-use NAT64: a private translator, never a target
)

# Not public, but a self-hosted instance can legitimately live here, so these are
# treated as private (opt-in eligible) rather than hard-blocked. CPython reports
# neither as ``is_private``, so both were reachable in *both* states before.
_PRIVATE_EXTRA = (
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT — Tailscale's whole range
    ipaddress.ip_network("fec0::/10"),  # IPv6 site-local
)


_NAT64 = ipaddress.ip_network("64:ff9b::/96")  # RFC 6052 well-known prefix: the low 32 bits ARE the IPv4 address


def embedded_ipv4(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 address carries, for the one encoding each of these uses (#18261), else ``None``.

    IPv4-mapped (``::ffff:a.b.c.d``), NAT64 (``64:ff9b::/96``), IPv4-compatible (``::a.b.c.d``, deprecated;
    ``::`` and ``::1`` keep their own classification) and Teredo (the client address). 6to4 is NOT unwrapped:
    ``2002::/16`` is refused whole by ``_NEVER_ROUTABLE``. An IPv4 cannot embed further, so one level is all.
    """
    if not isinstance(ip, ipaddress.IPv6Address):
        return None
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if int(ip) >> 32 == 0 and int(ip) > 1:
        return ipaddress.IPv4Address(int(ip))
    teredo = ip.teredo
    return teredo[1] if teredo is not None else None


def _ip_is_hard_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True for addresses that are never a legitimate egress target (#13625).

    Loopback, link-local (which covers the 169.254.169.254 cloud-metadata
    endpoint), multicast, reserved and unspecified. These stay blocked even when
    a deployment opts into private-network egress: an operator hosting Confluence
    on an RFC-1918 address is a real deployment, whereas an operator hosting it
    on the metadata endpoint is not.
    """
    # Unwrap ::ffff:a.b.c.d explicitly so v4 policy applies to it by intent
    # rather than incidentally via is_reserved.
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        return _ip_is_hard_blocked(mapped)
    # Every other encoding (NAT64, compat, Teredo) is judged by its OWN address too, below: ::/8 refuses NAT64
    # and compat whole, so the embedded IPv4 only adds a refusal and never admits an address (#18261).
    embedded = embedded_ipv4(ip)
    if embedded is not None and _ip_is_hard_blocked(embedded):
        return True
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return True
    return any(ip in net for net in _NEVER_ROUTABLE if ip.version == net.version)


def _ip_is_private(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True for RFC-1918 / ULA addresses — separable from the hard blocks (#13625)."""
    if ip.is_private and not _ip_is_hard_blocked(ip):
        return True
    if any(ip in net for net in _PRIVATE_EXTRA if ip.version == net.version):
        return True
    # IPv6 Unique Local Addresses (fc00::/7) — redundant with is_private on
    # modern Python but kept explicit as defence-in-depth.
    return isinstance(ip, ipaddress.IPv6Address) and ip in _IPV6_ULA


def _ip_is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_private: bool = False) -> bool:
    """Return True if an IP is an acceptable egress target.

    With *allow_private* the RFC-1918/ULA range is permitted — self-hosted
    Confluence/GitLab/Nextcloud instances legitimately live there — while the
    hard blocks above still apply. Default is unchanged: public only.
    """
    embedded = embedded_ipv4(ip)
    if embedded is not None and not _ip_is_public(embedded, allow_private=allow_private):
        return False  # NAT64 / compat / Teredo around a private or hard-blocked IPv4 (#18261)
    if _ip_is_hard_blocked(ip):
        return False
    if _ip_is_private(ip):
        return allow_private
    return True


def _unbracket(host: str) -> str:
    """*host* without ONE enclosing ``[...]`` pair; stray brackets are kept."""
    return host[1:-1] if host.startswith("[") and host.endswith("]") else host


def _parse_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """*host* as an IP literal, or ``None``. The ONE parse of a literal; the zone id is parsed, not stripped.

    ``ipaddress`` takes a valid IPv6 scope id natively and rejects a zone on IPv4 or an empty one, so
    ``8.8.8.8%x`` and ``fe80::1%`` are not literals (they must never classify as a public address).
    """
    try:
        return ipaddress.ip_address(_unbracket(host))
    except ValueError:
        return None


def _bare_literal(host: str) -> str:
    """The text of an already-parsed literal: no enclosing brackets, no zone id (for results and messages)."""
    return _unbracket(host).split("%", 1)[0]


def _literal_verdict(host: str, *, allow_private: bool = False) -> bool | None:
    """The verdict on *host* when it is an IP literal, else ``None`` (it needs resolving) (#23332).

    The one classification of a literal, shared by the sync and the async guard, so neither depends on what a
    resolver answers for a numeric host. inet_aton forms (``127.1``, ``2130706433``, ``0x7f.1``) do not parse
    here and stay with the resolver and the post-resolution check.
    """
    ip = _parse_literal(host)
    return None if ip is None else _ip_is_public(ip, allow_private=allow_private)


def _name_verdict(host: str, allow_private: bool) -> bool | None:
    """The verdict on *host* needing no DNS (private name, private TLD, IP literal), else ``None``."""
    # Reject bare private names and private TLDs outright — no DNS needed.
    if host == "localhost":
        return False  # loopback is hard-blocked in both states (#13625)
    if any(host.endswith(tld) for tld in _PRIVATE_TLDS) and not allow_private:
        return False
    # If host is a literal IP, check directly without DNS.
    return _literal_verdict(host, allow_private=allow_private)


def _resolves_all_public(host: str, allow_private: bool) -> bool:
    """Resolve *host* (blocking) and reject if *any* A/AAAA record is non-public."""
    prev_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(_DNS_TIMEOUT_SECONDS)
    try:
        infos = socket.getaddrinfo(host, None)
    finally:
        socket.setdefaulttimeout(prev_timeout)
    if not infos:
        return False
    for info in infos:
        addr = info[4][0]
        # Strip IPv6 scope id (e.g. "fe80::1%eth0") before parsing.
        addr = addr.split("%", 1)[0]  # type: ignore[union-attr]  # GH#7105: info[4] is always (str,...) for TCP/UDP
        if not _ip_is_public(ipaddress.ip_address(addr), allow_private=allow_private):
            return False
    return True


def is_public_url(url: str, *, allow_private: bool = False) -> bool:
    """Return True only for public HTTP/HTTPS URLs.

    Resolves the hostname via DNS and rejects if *any* resolved address is
    private, loopback, link-local, multicast, reserved, or unspecified. This
    closes the SSRF hole where an internal hostname like
    ``intranet-db.company`` or a DNS-rebinding label like
    ``10-0-0-1.my-domain.com`` would otherwise be proxied via Jina Reader
    or other URL-fetching surfaces.

    **Note:** this performs a blocking DNS lookup; callers on the async
    path must use :func:`is_public_url_async` instead.
    """
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").lower()
        if not host:
            return False
        verdict = _name_verdict(host, allow_private)
        if verdict is not None:
            return verdict
        return _resolves_all_public(host, allow_private)
    except (socket.gaierror, socket.timeout, ValueError, OSError):
        # Fail closed — any failure to verify means "not public".
        return False


async def is_public_url_async(url: str, *, allow_private: bool = False) -> bool:
    """Async wrapper: run the blocking DNS check in the default executor."""
    loop = asyncio.get_running_loop()
    if not allow_private:
        # Call shape preserved exactly (#13625): callers and tests substitute
        # ``is_public_url`` with a one-argument callable, and forwarding a
        # keyword unconditionally broke every such seam.
        return await loop.run_in_executor(None, is_public_url, url)
    return await loop.run_in_executor(None, functools.partial(is_public_url, url, allow_private=True))


LOOPBACK, PRIVATE, PUBLIC = "loopback", "private", "public"


def ip_locality(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    """``loopback`` / ``private`` / ``public`` for one address, by this module's own range rules.

    Private is RFC 1918, ULA, CGNAT and link-local (``fe80::/10`` included). Multicast, reserved and unspecified
    addresses are never a place a prompt is kept on the operator's network, so they classify as ``public``.
    """
    # Mapped ONLY: a NAT64/compat/Teredo address around a private IPv4 is not a private destination, so it stays
    # classified by its own address (the full unwrap belongs to the egress verdict, not to locality).
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip.is_loopback:
        return LOOPBACK
    if ip.is_link_local or _ip_is_private(ip):
        return PRIVATE
    return PUBLIC


IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


async def resolve_url_addresses_async(url: str, *, timeout: float = _DNS_TIMEOUT_SECONDS) -> list[IPAddress]:
    """Every address *url*'s host resolves to, in ONE lookup; empty for no host or an unresolvable one.

    An IP-literal host is returned as is, without a lookup. Callers that must classify AND apply the hard
    blocks (#19822) take this list once and judge both from it, so a host that answers differently on a
    second lookup (DNS rebinding) cannot be admitted by the second answer.
    """
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return []
    literal = _parse_literal(host)
    if literal is not None:
        return [ipaddress.ip_address(_bare_literal(host))]
    return await _resolve_addresses(host, timeout)


def locality_of_addresses(addresses: Collection[IPAddress]) -> str:
    """The class of a resolved address set: ``public`` if empty or any address is public, else the common class."""
    classes = {ip_locality(ip) for ip in addresses}
    if not classes or PUBLIC in classes:
        return PUBLIC
    return LOOPBACK if classes == {LOOPBACK} else PRIVATE


def any_hard_blocked(addresses: Collection[IPAddress]) -> bool:
    """True if any address is never a legitimate egress target (loopback, link-local/metadata, reserved, ...)."""
    return any(_ip_is_hard_blocked(ip) for ip in addresses)


async def url_locality_async(url: str, *, timeout: float = _DNS_TIMEOUT_SECONDS) -> str:
    """The locality class of *url*'s host, resolved to addresses and failing closed.

    A hostname is ``loopback`` or ``private`` only when it resolves and EVERY address does; an unresolvable or
    empty host, or any public address among the answers, makes it ``public``.
    """
    return locality_of_addresses(await resolve_url_addresses_async(url, timeout=timeout))


async def _resolve_addresses(host: str, timeout: float) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Every address *host* resolves to; empty when it does not resolve in time."""
    try:
        infos = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM), timeout=timeout
        )
    except (TimeoutError, OSError):
        return []
    found = []
    for info in infos:
        text = info[4][0]
        try:
            found.append(ipaddress.ip_address(text.split("%", 1)[0] if isinstance(text, str) else ""))
        except ValueError:
            continue
    return found


# Cloud metadata and platform endpoints outside the link-local range: refused for a browser in every mode (#16562).
_CLOUD_METADATA = frozenset(
    ipaddress.ip_address(text)
    for text in ("100.100.100.200", "168.63.129.16", "192.0.0.192", "fd00:ec2::254", "fd20:ce::254")
)


def browser_target_allowed(ip: IPAddress, *, internal: bool = False) -> bool:
    """Whether a browser page may connect to *ip* (#16562). The two modes never overlap.

    By default public addresses only. *internal* is an operator's own page: loopback and private addresses only,
    so nothing running there can reach a public one. Link-local, metadata, multicast, reserved, unspecified and
    IPv6 forms carrying an IPv4 address (other than IPv4-mapped) are refused internally too.
    """
    candidate = getattr(ip, "ipv4_mapped", None) or ip
    if candidate in _CLOUD_METADATA or embedded_ipv4(candidate) in _CLOUD_METADATA:
        return False
    if not internal:
        return _ip_is_public(candidate)
    if candidate.is_loopback:
        return True
    if embedded_ipv4(candidate) is not None:
        return False  # e.g. a Teredo address, which names a public client
    return _ip_is_public(candidate, allow_private=True) and not _ip_is_public(candidate)


async def resolve_egress_addresses(
    host: str,
    *,
    internal: bool = False,
    timeout: float = _DNS_TIMEOUT_SECONDS,
    resolve: Callable[[str, float], Awaitable[list[IPAddress]]] | None = None,
) -> list[str]:
    """The addresses a browser connection to *host* may dial, from ONE lookup; ``ValueError`` if refused.

    The caller must connect to these and never resolve *host* again, so a second answer cannot differ from the
    judged one. One refused address among the answers refuses the host.
    """
    host = _unbracket(host.strip().lower())
    literal = _parse_literal(host)
    if literal is not None:
        found = [ipaddress.ip_address(_bare_literal(host))]
    elif not host or (not internal and _name_verdict(host, False) is False):
        raise ValueError("host name is not a public address")
    else:
        found = await (resolve or _resolve_addresses)(host, timeout)
    if not found or not all(browser_target_allowed(ip, internal=internal) for ip in found):
        raise ValueError("host does not resolve to an allowed address")
    return [str(ip) for ip in found]


def _safe_literal_ip(host: str, allow_private: bool) -> str | None:
    """*host* as an IP literal when it is an acceptable target, ``None`` for a name, ``ValueError`` if refused."""
    verdict = _literal_verdict(host, allow_private=allow_private)
    if verdict is None:
        return None
    bare = _bare_literal(host)
    if not verdict:
        raise ValueError(f"Host '{host}' resolves to a non-public address: {bare}")
    return bare


def _first_safe_ip(host: str, infos: list, allow_private: bool) -> str:
    """The first usable IP literal of *infos*; ``ValueError`` if any result is non-public or none is usable."""
    safe_ip: str | None = None
    for info in infos:
        # getaddrinfo was asked for SOCK_STREAM, so every result is AF_INET or
        # AF_INET6 and sockaddr[0] is the address string. typeshed widens it to
        # str | int for the packet families this call cannot return; narrow it
        # rather than assume, and let anything else fall to the no-usable-IP
        # raise below instead of being treated as an address (#15134).
        host_part = info[4][0]
        if not isinstance(host_part, str):
            continue
        ip_str = host_part.split("%", 1)[0]  # strip IPv6 scope id
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if not _ip_is_public(ip, allow_private=allow_private):
            raise ValueError(f"Host '{host}' resolves to a non-public address: {ip_str}")
        if safe_ip is None:
            safe_ip = ip_str

    if safe_ip is None:
        raise ValueError(f"Host '{host}' has no usable public IP address")
    return safe_ip


async def resolve_safe_ip_async(
    host: str, *, timeout: float = _DNS_TIMEOUT_SECONDS, allow_private: bool = False
) -> str:
    """Resolve *host* and return the first globally-routable IP literal.

    Raises ``ValueError`` if the hostname resolves to any private, loopback,
    link-local, multicast, reserved, or unspecified address, or if DNS
    resolution fails. Callers should connect to the returned IP directly
    (bypassing DNS on the actual connection) to defeat DNS-rebind TOCTOU
    attacks.

    Parameters
    ----------
    host:
        Raw hostname or IP literal — not a full URL.
    timeout:
        DNS resolution timeout in seconds (default 2.0); past it, ``ValueError``.
    """
    literal_ip = _safe_literal_ip(host, allow_private)
    if literal_ip is not None:  # #23332: an IP literal is classified here, never left to the resolver's answer
        return literal_ip
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(loop.getaddrinfo(host, None, type=socket.SOCK_STREAM), timeout=timeout)
    except TimeoutError as exc:  # before OSError, its base class
        raise ValueError(f"DNS resolution timeout for {host}") from exc
    except (socket.gaierror, OSError) as exc:
        raise ValueError(f"Could not resolve host '{host}': {exc}") from exc

    return _first_safe_ip(host, infos, allow_private)


def require_allowlisted_https(url: str, allowed_hosts: Collection[str]) -> None:
    """Validate *url* as a safe outbound endpoint or raise ``ValueError`` (#11091).

    A superset SSRF guard for *server-configured* outbound endpoints (e.g. provider
    OAuth / token URLs). Unlike :func:`is_public_url` — which DNS-resolves an
    arbitrary user-supplied URL — this pins the request to an explicit host
    allowlist and the standard https port, so an allowlisted name can't be pivoted
    to reach another service or port. Consolidated here (per #11091 item 3) so the
    https / IP-literal / allowlist / port-pinning rules live in one SSRF module
    instead of being reimplemented at each caller.

    Raises ``ValueError`` with a human-readable reason (stdlib only, no transport
    dependency); callers translate it to their own error type (e.g. HTTP 400).

    Rules — any violation raises:
    - scheme must be ``https``
    - host must be present and not an IP literal (blocks 127.0.0.1, 10.x,
      169.254.169.254, ``::1``, …)
    - host (lowercased) must be in *allowed_hosts*
    - port must be the standard https port (``None`` or 443); a malformed port raises
    """
    try:
        parsed = urlparse(url)
    except Exception:
        raise ValueError("Invalid URL")

    if parsed.scheme != "https":
        raise ValueError("Only https URLs are permitted")

    host = parsed.hostname or ""
    if not host:
        raise ValueError("URL has no host")

    # ip_address() raises ValueError when host is NOT an IP; use a flag so the
    # "is a literal" rejection isn't swallowed by the same except clause.
    try:
        ipaddress.ip_address(host)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False
    if is_ip_literal:
        raise ValueError("IP-literal hosts are not permitted")

    if host.lower() not in allowed_hosts:
        raise ValueError(f"Host '{host}' is not in the allowlist")

    # urlparse defers port parsing to attribute access, so a malformed port
    # (e.g. ``:99999``) raises ValueError here — surface it as a clear reason
    # rather than letting it escape unhandled (#11066).
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("URL has an invalid port")
    if port not in (None, 443):
        raise ValueError("Only the standard https port (443) is permitted")


def host_matches(host: str, domain: str) -> bool:
    """Return True iff *host* is exactly *domain* or a subdomain of it (#11226).

    Domain-boundary-aware trust check. Unlike a substring test (``domain in host``)
    or an unanchored ``host.endswith(domain)``, this cannot be fooled by an
    attacker-controlled name that merely *contains* or *ends with* a trusted label:
    ``evilgithub.com`` does NOT match ``github.com``, while ``github.com`` and
    ``sub.github.com`` do. Case-insensitive and tolerant of a trailing FQDN dot.
    """
    host = host.lower().rstrip(".")
    domain = domain.lower().rstrip(".")
    return host == domain or host.endswith("." + domain)


__all__ = [
    "embedded_ipv4",
    "is_public_url",
    "is_public_url_async",
    "resolve_safe_ip_async",
    "require_allowlisted_https",
    "get_oauth_allowed_hosts",
    "host_matches",
    "browser_target_allowed",
    "resolve_egress_addresses",
]


def url_without_query(url: str) -> str:
    """*url* for a log or a published event: no query, no fragment, no userinfo.

    Everything after ``?`` or ``#`` goes, whatever the parameter is called: a search text sits
    in a consent page's own parameter as often as in ``q``. An ``@`` in the cut part may end a
    password with ``?`` or ``#`` in it, whose first half would stay; then nothing is shown.
    """
    bare = url.split("?", 1)[0].split("#", 1)[0]
    if "@" in url[len(bare) :]:
        return REDACTED_PLACEHOLDER
    return redact_url_userinfo(bare, mask_username=True)
