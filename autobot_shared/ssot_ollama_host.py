# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place the Ollama client address is derived from the environment (#18357).

The home is ``config.vm.ollama`` + ``config.port.ollama``, read as a URL through ``config.ollama_url``.

Precedence, first one that names a dialable address wins:

1. ``AUTOBOT_OLLAMA_ENDPOINT``, when it is not the built-in default.
2. ``AUTOBOT_OLLAMA_URL``, when it is not a loopback default.
3. ``AUTOBOT_OLLAMA_HOST`` (with ``AUTOBOT_OLLAMA_PORT``).
4. ``OLLAMA_HOST``, a legacy input. Ollama's own server reads this name as its BIND address, so it may be
   a bare host, ``host:port``, ``:port`` or a URL. A bind-all address (``0.0.0.0``, ``::``) is never dialed;
   its port is kept, because a server bound on all interfaces is reachable on loopback at that port.
5. Loopback.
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
from autobot_shared.secret_redaction import RedactedReprMixin
from autobot_shared.ssot_paths import ssot_env_file
from autobot_shared.ssot_reachable_host import is_unspecified_host

if TYPE_CHECKING:
    from autobot_shared.ssot_config import AutoBotConfig

logger = logging.getLogger(__name__)  # stdlib: runs while the settings that configure logging are being built

_DEFAULT_HOST = "127.0.0.1"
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


def _is_dialable(host: str) -> bool:
    """True for a non-blank host that is not a bind-all sentinel."""
    return bool(host.strip()) and not is_unspecified_host(host)


def _split(value: str) -> tuple[str, str, int | None, str]:
    """``(scheme, host, port, path)``; raises ``ValueError`` on a malformed port or bracket."""
    try:
        return "http", str(ipaddress.IPv6Address(value)), None, ""  # a bare IPv6 literal has no port
    except ValueError:
        pass
    has_scheme = "://" in value
    parts = urlsplit(value if has_scheme else f"//{value}")
    scheme = parts.scheme.lower() or "http"
    port = parts.port
    if port is None and has_scheme:
        port = _SCHEME_PORTS.get(scheme)
    return scheme, parts.hostname or "", port, parts.path.rstrip("/")


def parse_ollama_address(value: str) -> OllamaAddress | None:
    """Parse a host, ``host:port`` or URL; ``None`` for a blank or unreadable value."""
    text = value.strip()
    if not text:
        return None
    try:
        scheme, host, port, path = _split(text)
    except ValueError:
        log_once(logger, logging.WARNING, "ollama-address-unreadable", "An Ollama address setting is unreadable.")
        return None
    if not _is_dialable(host):
        return OllamaAddress(scheme, None, port, path)
    return OllamaAddress(scheme, f"[{host}]" if ":" in host else host, port, path)


def apply_ollama_address(config: AutoBotConfig) -> None:
    """Settle ``vm.ollama`` / ``port.ollama`` so that every reader of them dials the same node."""
    inputs, current = config.ollama_inputs, config.vm.ollama
    if _is_dialable(inputs.primary_host):
        return
    if current != _DEFAULT_HOST and _is_dialable(current):
        return  # a VMConfig handed in explicitly
    legacy = parse_ollama_address(inputs.legacy_host)
    config.vm.ollama = (legacy.host if legacy else None) or _DEFAULT_HOST
    if legacy and legacy.port and "ollama" not in config.port.model_fields_set:
        config.port.ollama = legacy.port


def _explicit_url(value: str, default: str) -> str | None:
    """``AUTOBOT_OLLAMA_URL`` when it names a dialable node other than the shipped *default* or its localhost twin."""
    url = value.strip().rstrip("/")
    if "://" not in url or url in (default, default.replace(_DEFAULT_HOST, "localhost")):
        return None
    parsed = parse_ollama_address(url)
    return url if parsed and parsed.host else None


def ollama_client_url(config: AutoBotConfig) -> str:
    """The URL clients dial, by the precedence in the module docstring."""
    endpoint = config.llm.ollama_endpoint
    default = str(type(config.llm).model_fields["ollama_endpoint"].default)
    if endpoint and endpoint != default:
        return endpoint
    inputs = config.ollama_inputs
    explicit = _explicit_url(inputs.client_url, default)
    if explicit:
        return explicit
    scheme, path = "http", ""
    legacy = None if _is_dialable(inputs.primary_host) else parse_ollama_address(inputs.legacy_host)
    if legacy and legacy.host == config.vm.ollama:
        scheme, path = legacy.scheme, legacy.path  # an https or path-prefixed OLLAMA_HOST keeps both
    return f"{scheme}://{config.vm.ollama}:{config.port.ollama}{path}"
