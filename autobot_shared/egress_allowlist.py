# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The internal-origin allowlist behind ``EGRESS_POLICY`` (#17576, AC4).

Rule 8 wants every outbound request guarded; AutoBot's own service-to-service
traffic must still reach hosts that are loopback on a single-host deployment,
which :mod:`autobot_shared.url_safety` hard-blocks in both modes. The policy is
therefore "internal origins bypass the check, everything else must be public",
and this module is the one place that says what *internal* means.

**Exact origin match, never a bare host.** An origin is ``scheme://host:port``
with the port always explicit. A known-internal host on another port is a
different service, possibly a different trust domain, so it is NOT internal.

**One normaliser** (:func:`normalize_origin`) is used both to build the set and
to match against it, so the two sides cannot disagree about case, default ports
or IPv6 brackets.

**Only for server-chosen URLs.** ``EGRESS_POLICY`` (which consults this set) is for URLs the server
picked itself -- from the SSOT or operator configuration. A URL a user, an LLM or a document supplied
must use ``guard_egress=False`` (public-only, no internal trust): trusting an internal origin there
would let the requester aim the server at its own services.

**Config LLM base URLs are not trusted as internal.** The OpenAI and Anthropic base URLs (and any other
operator-set LLM gateway URL) stay on the public-only check; a private gateway needs an owner policy decision.

**Residual, stated rather than discovered (#18199).** Matching compares origin *strings* and does not
resolve DNS. A DNS-named config host is trusted wherever the name resolves at request time.

**Strict URLs only.** The bypass is granted only to a URL whose raw ``scheme://host[:port]`` prefix
equals the parsed origin textually, with no userinfo, backslash, whitespace, control or
percent-encoded character in the authority (:func:`strict_origin`). ``urlparse`` and the HTTP clients
(urllib3, yarl, httpx) disagree about a backslash before an `@` in the authority; anything
not strictly shaped is not internal and falls through to the public-only check.

Static origins come from the SSOT (:data:`autobot_shared.ssot_config.config`).
Dynamic origins (e.g. SLM-managed nodes) arrive through providers registered
with :func:`register_internal_origin_provider`; their result is cached for
``EGRESS_INTERNAL_ORIGINS_TTL_S`` and a failing provider never breaks the
static set.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import threading
import time
from typing import Awaitable, Callable, Iterable, Optional
from urllib.parse import urlparse

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.plugin_attribution import current_plugin, record_reversal
from autobot_shared.url_safety import embedded_ipv4

logger = get_logger(__name__)

#: Seconds a provider-derived origin set is reused before providers run again.
EGRESS_INTERNAL_ORIGINS_TTL_S: int = env_int("AUTOBOT_EGRESS_INTERNAL_ORIGINS_TTL_S", 60)

#: Seconds one provider may take before it is abandoned for this refresh (static origins still apply).
EGRESS_PROVIDER_TIMEOUT_S: int = env_int("AUTOBOT_EGRESS_PROVIDER_TIMEOUT_S", 5)

_DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}

OriginProvider = Callable[[], Awaitable[Iterable[str]]]
OriginSource = Callable[[], Iterable[str]]

_providers: list[OriginProvider] = []
_sources: list[OriginSource] = []  # sync, in-memory, uncached: read on every check (#23502)
_entry_owners: dict[Callable, str] = {}  # which package added a provider or source; the base's are not in it (#23844)
#: (expiry, provider origins, every provider answered, the providers asked)
_cache: tuple[float, frozenset[str], bool, list[OriginProvider]] | None = None
_generation = 0  # bumped by every registration/invalidation; a refresh that straddles a bump is not cached
_state_lock = threading.Lock()  # guards the cache publish and every mutation; invalidation can come from any thread


def normalize_origin(url: object) -> Optional[str]:
    """``scheme://host:port`` for *url*, or ``None`` when it has no usable origin.

    Scheme and host are lowercased, IPv6 hosts are bracketed, and the port is
    explicit (defaulted by scheme). Path, query and userinfo are ignored. A
    scheme-less string, an unparsable one, or a scheme with neither an explicit
    port nor a known default yields ``None``.
    """
    if not isinstance(url, str):
        return None
    try:
        parsed = urlparse(url.strip())
        scheme, host, port = parsed.scheme.lower(), parsed.hostname, parsed.port
    except ValueError:
        return None
    port = port or _DEFAULT_PORTS.get(scheme)
    if not scheme or not host or not parsed.netloc or port is None:
        return None
    return f"{scheme}://{f'[{host}]' if ':' in host else host}:{port}"


_ALWAYS_REFUSED_HOSTS = frozenset(ipaddress.ip_address(h) for h in ("169.254.169.254", "fd00:ec2::254"))


def _never_internal(origin: str) -> bool:
    """True for a literal link-local, cloud-metadata or unspecified host (loopback stays: single-host default).

    Also when the address is one of those written as another IPv6 encoding of an IPv4 address (#18261): the
    shared :func:`embedded_ipv4` (mapped, NAT64, compat, Teredo) and 6to4. The zone id is dropped first, as
    ``IPv6Address`` equality includes it.
    """
    host = origin.split("://", 1)[1].rsplit(":", 1)[0].strip("[]")
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False  # a DNS name: not resolved here (#18199)
    candidates = [ip, embedded_ipv4(ip), getattr(ip, "sixtofour", None)]
    return any(c.is_link_local or c.is_unspecified or c in _ALWAYS_REFUSED_HOSTS for c in candidates if c is not None)


def _normalized(urls: Iterable[object]) -> frozenset[str]:
    """Normalised origins of *urls*, minus any literal host that must never be trusted as internal."""
    kept = set()
    for origin in filter(None, (normalize_origin(u) for u in urls)):
        if _never_internal(origin):
            logger.warning("Dropping internal-origin %s: link-local / metadata / unspecified host", origin)
        else:
            kept.add(origin)
    return frozenset(kept)


def _ssot_service_urls() -> list[str]:
    """Node-to-node HTTP targets the SSOT declares (found by reading ``AutoBotConfig`` in ssot_config.py).

    ``backend_url``, ``ollama_url``, ``aistack_url``, ``npu_worker_url``, ``tts_worker_url``,
    ``browser_service_url`` and ``slm_url`` are URL properties; ChromaDB has none and is built from
    ``vm.chromadb`` + ``port.chromadb``. :func:`_server_called_urls` adds the targets server code calls
    that the SSOT declares differently.

    Deliberately absent: ``redis_url`` (``redis://``, never HTTP egress), ``chrome_cdp_url`` (Playwright
    ``connect_over_cdp`` only -- allowlisting it would expose CDP ``/json/*`` control), ``vnc_url`` (a link
    for a human) and ``websocket_url`` (handed to clients).
    """
    from autobot_shared.ssot_config import config

    names = (
        "backend_url",
        "ollama_url",
        "aistack_url",
        "npu_worker_url",
        "tts_worker_url",
        "browser_service_url",
        "slm_url",
    )
    urls = [getattr(config, name, "") for name in names]
    urls.append(f"http://{config.vm.chromadb}:{config.port.chromadb}")
    return urls + _server_called_urls()


def _ws_scheme(url: str) -> str:
    """*url* with ``http``/``https`` mapped to ``ws``/``wss`` (same host and port): the SLM event socket."""
    return re.sub(r"^http(s?)://", r"ws\1://", url, count=1, flags=re.IGNORECASE)


def _server_called_urls() -> list[str]:
    """Origins the server itself calls, each from its SSOT source (never a second literal list).

    The earlier exclusion of ``frontend_url`` and the VNC link was about callers that only hand a link
    to a human. These are here because server code requests them: ``api/analytics.py`` health check
    (frontend), ``api/vnc_proxy.py`` ``VNC_ENDPOINTS`` HTTP and websockify calls (``vm.main`` and
    ``vm.browser`` on ``port.vnc``; the websockify call is ``wss://``, so both schemes), and
    ``api/monitoring.py`` Alertmanager queries (``ServiceURLs.ALERTMANAGER_API``), the SLM event websocket
    (``config.slm_url`` with the scheme mapped http->ws, https->wss), and the local LLM servers the provider
    health probes call (``config.llm.lmstudio_host`` and ``config.vllm_host``, both full URLs) and the GPU Ollama chat
    routing target (``config.llm.ollama_gpu_endpoint``).
    Prometheus is deliberately absent: its host is derived two ways (``vm.main`` vs ``REDIS_VM_IP``), pending #18326.
    """
    from autobot_shared.deployment_profile import try_frontend_url
    from autobot_shared.network_constants import ServiceURLs
    from autobot_shared.ssot_config import config

    return [
        *filter(None, [try_frontend_url(config)]),  # unset AUTOBOT_FRONTEND_SERVED_BY: left out, not guessed (#19326)
        *(
            f"{scheme}://{host}:{config.port.vnc}"
            for host in (config.vm.main, config.vm.browser)
            for scheme in ("http", "wss")
        ),
        ServiceURLs.ALERTMANAGER_API,
        _ws_scheme(config.slm_url),
        config.llm.lmstudio_host,
        config.vllm_host,
        config.llm.ollama_gpu_endpoint,  # GPU-routed chat Ollama (#1070); '' when unset is dropped
    ]


def _source_origins() -> frozenset[str]:
    """Origins of every registered sync source, read now; a raising source loses only its own (fails closed)."""
    sources = _in_force(_sources)
    found: set[str] = set()
    for source in sources:
        try:
            found |= _normalized(source())
        except Exception:
            logger.warning("Internal-origin source %r failed; its origins are not admitted", source, exc_info=True)
    return frozenset(found)


def static_internal_origins() -> frozenset[str]:
    """Origins derived from the SSOT plus the sync sources, recomputed on every call (config may reload)."""
    return _normalized(_ssot_service_urls()) | _source_origins()


def internal_origins_snapshot() -> frozenset[str]:
    """Static SSOT origins plus the last cached provider origins, without awaiting (#20144).

    For a synchronous send-time check running on a client library's own thread, where the async
    provider refresh cannot be driven. A stale cache entry is used as-is (never refreshed here);
    an empty cache means no provider origins are known yet, so only the static set is returned.
    """
    cache = _cache_in_force()
    cached = cache[1] if cache is not None else frozenset()
    return static_internal_origins() | cached


def internal_origins_snapshot_if_complete() -> frozenset[str] | None:
    """:func:`internal_origins_snapshot`, or ``None`` when provider coverage is unknown (#19822).

    Reads the cache once, so the completeness verdict and the origins come from the same state (a check-then-read
    pair could straddle an invalidation). ``None`` while providers are registered and the cache is cold, or when
    the last refresh lost a provider: a caller that must not admit an unlisted destination refuses on ``None``.
    """
    cache = _cache_in_force()
    if cache is None and _providers:
        return None
    if cache is not None and not cache[2]:
        return None
    return static_internal_origins() | (cache[1] if cache is not None else frozenset())


def internal_origin_cache_warm() -> bool:
    """False while providers are registered but their origins are not cached (cold after an invalidation).

    A sync caller that needs the full internal set must refuse while this is False: the snapshot then lacks
    the provider origins and would treat them as unknown. No providers means nothing is missing (#19822).
    """
    cache = _cache_in_force()
    return (cache is not None and cache[2]) or (cache is None and not _providers)


def _in_force(entries: list) -> list:
    """*entries* without those of a package that is not running: its origins count only while it is enabled (#23844)."""
    with _state_lock:
        owned = [(entry, _entry_owners.get(entry)) for entry in entries]
    if not any(owner for _entry, owner in owned):
        return [entry for entry, _owner in owned]
    from autobot_shared.plugin_sdk.hooks import is_package_running  # noqa: PLC0415  (only where a package added one)

    return [entry for entry, owner in owned if owner is None or is_package_running(owner)]


def _cache_in_force() -> tuple[float, frozenset[str], bool, list[OriginProvider]] | None:
    """The cached answers, or None once a package that adds a provider was enabled or disabled after them."""
    cache = _cache
    return cache if cache is None or cache[3] == _in_force(_providers) else None


def _is_new_entry(entries: list, entry: Callable) -> bool:
    """Whether *entry* is still to be added to *entries*; the caller holds ``_state_lock`` and adds it.

    One a package adds leaves when the package is unloaded, and is the base's once the base adds it too.
    """
    owner = current_plugin()
    if owner is None:
        _entry_owners.pop(entry, None)
    if entry in entries:
        return False
    if owner is None:
        return True
    _entry_owners[entry] = owner

    def remove(leaving: str) -> None:
        with _state_lock:
            if _entry_owners.get(entry) != leaving:
                return
            del _entry_owners[entry]
            entries.remove(entry)
        invalidate_internal_origin_cache()

    record_reversal(owner, remove)
    return True


def register_internal_origin_provider(provider: OriginProvider) -> None:
    """Add an async callable yielding extra internal URLs/origins (e.g. SLM nodes).

    Registering invalidates the cache so the new provider is consulted at once.
    """
    global _cache, _generation
    with _state_lock:
        if _is_new_entry(_providers, provider):
            _providers.append(provider)
        _cache = None
        _generation += 1


def register_internal_origin_source(source: OriginSource) -> None:
    """Add a synchronous callable yielding extra internal URLs/origins from in-memory state (no I/O).

    Unlike a provider it is never cached: :func:`static_internal_origins` calls it on every check, so a change
    in its source is seen at once. It does not touch the provider cache or its completeness flag.

    Contract: a source reads memory only. It does no I/O and never blocks, because it runs inline on every
    egress check, with no timeout (a provider has one). Anything slower belongs in a provider.
    Note that :func:`reset_internal_origin_state` drops every source, so a test that resets re-registers
    what it needs.
    """
    with _state_lock:
        if _is_new_entry(_sources, source):
            _sources.append(source)


def invalidate_internal_origin_cache() -> None:
    """Drop the cached provider origins so the next check re-runs the providers (a provider's source changed)."""
    global _cache, _generation
    with _state_lock:
        _cache = None
        _generation += 1


async def _provider_origins() -> frozenset[str]:
    global _cache
    now = time.monotonic()
    cache = _cache_in_force()
    if cache is not None and now < cache[0]:
        return cache[1]
    started_at = _generation
    asked = _in_force(_providers)
    answers: list[tuple[OriginProvider, frozenset[str]]] = []
    complete = True
    for provider in asked:
        try:
            answers.append((provider, _normalized(await asyncio.wait_for(provider(), EGRESS_PROVIDER_TIMEOUT_S))))
        except Exception:
            complete = False
            logger.warning("Internal-origin provider %r failed; static origins only", provider, exc_info=True)
    running = _in_force(_providers)  # a package can have been disabled while its provider was answering
    result = frozenset().union(*(origins for provider, origins in answers if provider in running))
    # A registration or invalidation during the awaits above makes this result stale: the caller may use
    # it, but the cache stays cold so the next check re-runs the providers (fail closed meanwhile). The
    # check and the assignment share ``_state_lock`` with the mutators, which may run on another thread.
    with _state_lock:
        if _generation == started_at and all(provider in asked for provider in running):
            _cache = (now + EGRESS_INTERNAL_ORIGINS_TTL_S, result, complete, running)
    return result


async def internal_origins() -> frozenset[str]:
    """Static SSOT origins plus the (TTL-cached) provider origins.

    What a package added counts by its state, which another process may have changed: it is read again first, as
    before a hook runs (#23844). The synchronous snapshots use the state last read.
    """
    if _entry_owners:
        from autobot_shared.plugin_sdk.hooks import refresh_plugin_activity  # noqa: PLC0415  (as in _in_force)

        await refresh_plugin_activity()
    return static_internal_origins() | await _provider_origins()


_UNSAFE_AUTHORITY = re.compile(r"[\\@%\s\x00-\x1f\x7f]|[^\x00-\x7f]")


def strict_origin(url: object) -> Optional[str]:
    """:func:`normalize_origin` of *url*, but only when every HTTP parser would read it the same way.

    ``None`` for a URL with userinfo, a backslash, whitespace/control/non-ASCII or percent-encoded
    characters in the authority, or whose raw ``scheme://authority`` text differs from the parsed origin
    (e.g. a zero-padded port).
    """
    origin = normalize_origin(url)
    if origin is None or not isinstance(url, str):
        return None
    scheme, sep, rest = url.partition("://")
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    if not sep or _UNSAFE_AUTHORITY.search(authority) or _UNSAFE_AUTHORITY.search(scheme):
        return None
    raw = f"{scheme}://{authority}".lower()
    default_port = _DEFAULT_PORTS.get(scheme.lower())
    return origin if raw == origin or (default_port and raw + f":{default_port}" == origin) else None


def operator_origins(entries: Iterable[object]) -> frozenset[str]:
    """Strictly shaped origins of operator-listed URLs, minus literal link-local/metadata/unspecified hosts.

    For an operator-named allowlist of exact origins that is NOT the SSOT service set (e.g. LLM tracing
    destinations, #19933): the same strictness as :func:`is_internal_origin`, the same refused hosts as
    :func:`_normalized`, without trusting any SSOT service.
    """
    return frozenset(o for o in (strict_origin(e) for e in entries) if o and not _never_internal(o))


async def is_internal_origin(url: str) -> bool:
    """True when *url* is strictly shaped and its exact origin is in :func:`internal_origins`."""
    origin = strict_origin(url)
    return origin is not None and origin in await internal_origins()


def reset_internal_origin_state() -> None:
    """Drop providers, sources and the cache (test isolation)."""
    global _cache, _generation
    with _state_lock:
        _providers.clear()
        _sources.clear()
        _entry_owners.clear()
        _cache = None
        _generation += 1
