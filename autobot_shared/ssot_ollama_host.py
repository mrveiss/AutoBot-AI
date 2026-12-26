# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place the Ollama client address is derived from the environment (#18357).

One address wins and is written to all three places a reader may look: ``config.vm.ollama``,
``config.port.ollama`` and ``config.llm.ollama_endpoint`` (which ``config.ollama_url`` returns), so they agree.

Precedence, first one that names a dialable address wins:

1. ``AUTOBOT_OLLAMA_ENDPOINT``, then 2. ``AUTOBOT_OLLAMA_URL``. Scheme optional, ``http``/``https`` only, a
   trailing slash or ``/api`` removed.
3. ``AUTOBOT_OLLAMA_HOST`` (with ``AUTOBOT_OLLAMA_PORT``).
4. ``OLLAMA_HOST``, a legacy input. Ollama's own server reads this name as its BIND address, so it may be
   a bare host, ``host:port``, ``:port`` or a URL. A port it names (or its URL scheme implies) wins over a
   default ``AUTOBOT_OLLAMA_PORT``; any other ``AUTOBOT_OLLAMA_PORT`` wins over it.
5. Loopback.

A bind-all address (``0.0.0.0``, ``::``) is never dialed. In ``OLLAMA_HOST`` its port is still used, because a
server bound on all interfaces is reachable on loopback at that port.

**The shipped default counts as unset.** An endpoint or URL that is loopback on the default port is what the
shipped env files and installers write, so it never beats a configured host. Whether the field was set cannot
tell those apart from a deliberate value, so the value itself decides.
"""

from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from autobot_shared.logging_once import log_once
from autobot_shared.ollama_urls import ollama_base_url
from autobot_shared.secret_redaction import RedactedReprMixin
from autobot_shared.ssot_paths import ssot_env_file
from autobot_shared.ssot_reachable_host import is_unspecified_host

if TYPE_CHECKING:
    from autobot_shared.ssot_config import AutoBotConfig

logger = logging.getLogger(__name__)  # stdlib: runs while the settings that configure logging are being built

_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_HOST_NAMES = (_DEFAULT_HOST, "localhost")
_SCHEME_PORTS = {"http": 80, "https": 443}  # what Ollama itself assumes for a URL without a port


class OllamaAddressSettings(RedactedReprMixin, BaseSettings):
    """The raw environment inputs, kept as written so that blank and unset stay distinguishable."""

    model_config = SettingsConfigDict(env_file=ssot_env_file(), env_file_encoding="utf-8", extra="ignore")

    primary_host: str = Field(default="", alias="AUTOBOT_OLLAMA_HOST")
    legacy_host: str = Field(default="", alias="OLLAMA_HOST")
    client_url: str = Field(default="", alias="AUTOBOT_OLLAMA_URL")


@dataclass(frozen=True)
class OllamaAddress:
    """A parsed Ollama address; ``host`` is ``None`` when the value only binds or only names a port."""

    scheme: str
    host: str | None
    port: int | None
    path: str
    userinfo: str = ""


@dataclass(frozen=True)
class OllamaTarget:
    """The address that won: the URL clients dial, and the host and port inside it."""

    url: str
    host: str
    port: int


def _is_dialable(host: str) -> bool:
    """True for a non-blank host that is not a bind-all sentinel."""
    return bool(host.strip()) and not is_unspecified_host(host)


def _split(value: str) -> OllamaAddress:
    """The parts of a non-blank *value*; raises ``ValueError`` on a malformed port or bracket."""
    try:
        host = str(ipaddress.IPv6Address(value))  # a bare IPv6 literal has no port
    except ValueError:
        pass
    else:
        return OllamaAddress("http", f"[{host}]" if _is_dialable(host) else None, None, "")
    has_scheme = "://" in value
    parts = urlsplit(value if has_scheme else f"//{value}")
    scheme = parts.scheme.lower() or "http"
    port = parts.port
    if port is None and has_scheme:
        port = _SCHEME_PORTS.get(scheme)
    host = parts.hostname or ""
    dialed = (f"[{host}]" if ":" in host else host) if _is_dialable(host) else None
    return OllamaAddress(scheme, dialed, port, parts.path.rstrip("/"), parts.netloc.rpartition("@")[0])


def parse_ollama_address(value: str) -> OllamaAddress | None:
    """Parse a host, ``host:port`` or URL; ``None`` for a blank or unreadable value."""
    text = value.strip()
    if not text:
        return None
    try:
        return _split(text)
    except ValueError:
        return None


def _ignored(name: str, reason: str) -> None:
    """Say once that a setting is ignored, by NAME only: its value may carry credentials."""
    log_once(logger, logging.WARNING, f"ollama-ignored-{name}", "%s is ignored: %s.", name, reason)


def _accepted(name: str, value: str) -> OllamaAddress | None:
    """The one gate every address setting passes: readable, and ``http`` or ``https``."""
    if not value.strip():
        return None
    parsed = parse_ollama_address(value)
    if parsed is None:
        _ignored(name, "it is not a readable address")
    elif parsed.scheme not in _SCHEME_PORTS:
        _ignored(name, "only http and https are accepted")
    else:
        return parsed
    return None


def _render(address: OllamaAddress, host: str, port: int) -> str:
    """The URL of *host* and *port* with *address*'s scheme, user part and path (API suffixes removed)."""
    user = f"{address.userinfo}@" if address.userinfo else ""
    url = f"{address.scheme}://{user}{host}:{port}"
    return ollama_base_url(url + address.path) if address.path else url


def _named_node(name: str, value: str, default_port: int) -> OllamaTarget | None:
    """The node an endpoint or URL setting names; ``None`` when unusable or only the shipped default."""
    parsed = _accepted(name, value)
    if parsed is None:
        return None
    if parsed.host is None:
        _ignored(name, "it names no dialable host")
        return None
    port = parsed.port or default_port
    url = _render(parsed, parsed.host, port)
    if url in {f"http://{host}:{default_port}" for host in _DEFAULT_HOST_NAMES}:
        return None
    return OllamaTarget(url, parsed.host, port)


def _from_host(config: AutoBotConfig, default_port: int) -> OllamaTarget:
    """``AUTOBOT_OLLAMA_HOST``, else the legacy ``OLLAMA_HOST``, else loopback."""
    primary, host, port = config.ollama_inputs.primary_host, config.vm.ollama, config.port.ollama
    address = OllamaAddress("http", None, None, "")
    if not _is_dialable(primary):
        if primary.strip():
            _ignored("AUTOBOT_OLLAMA_HOST", "it binds all interfaces")
        # a dialable non-default host here was handed in on the VMConfig and is kept
        if host == _DEFAULT_HOST or not _is_dialable(host):
            legacy = _accepted("OLLAMA_HOST", config.ollama_inputs.legacy_host)
            host = (legacy.host if legacy else None) or _DEFAULT_HOST
            if legacy and legacy.port and port == default_port:
                port = legacy.port
            if legacy and legacy.host:
                address = legacy  # an https or path-prefixed OLLAMA_HOST keeps both
    return OllamaTarget(_render(address, host, port), host, port)


def resolve_ollama_address(config: AutoBotConfig) -> OllamaTarget:
    """The winning address, by the precedence in the module docstring."""
    default_port = int(type(config.port).model_fields["ollama"].default)
    for name, value in (
        ("AUTOBOT_OLLAMA_ENDPOINT", config.llm.ollama_endpoint),
        ("AUTOBOT_OLLAMA_URL", config.ollama_inputs.client_url),
    ):
        target = _named_node(name, value, default_port)
        if target:
            return target
    return _from_host(config, default_port)


def apply_ollama_address(config: AutoBotConfig) -> None:
    """Write the winning address to every field a reader may use, so that they all dial the same node."""
    target = resolve_ollama_address(config)
    config.vm.ollama, config.port.ollama = target.host, target.port
    config.llm.ollama_endpoint = target.url  # ``ollama_url`` and the per-model and per-provider defaults
