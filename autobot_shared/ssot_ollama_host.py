# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place the Ollama client address is derived from the environment (#18357).

Two things are derived, and they are not the same:

* ``config.ollama_url`` (and ``config.llm.ollama_endpoint``) is the address clients dial: the winner of the
  precedence below, gateway scheme, port and path included.
* ``config.vm.ollama`` and ``config.port.ollama`` are a NODE: its host, and the port its Ollama listens on. Code
  pairs that port with other hosts, so a URL or endpoint never writes it: only ``AUTOBOT_OLLAMA_PORT`` or a port
  written in a plain-``http``, path-less ``OLLAMA_HOST`` does. ``vm.ollama`` is taken from a winning address only
  when it is plain ``http``, has no path and dials that same port; otherwise it stays the configured node.

Precedence, first one that names a dialable address wins:

1. ``AUTOBOT_OLLAMA_ENDPOINT``, then 2. ``AUTOBOT_OLLAMA_URL``. Scheme optional, ``http``/``https`` only, a
   trailing slash or ``/api`` removed. Without a port, a URL keeps its scheme's default and a bare host takes
   ``AUTOBOT_OLLAMA_PORT``.
3. ``AUTOBOT_OLLAMA_HOST`` (with ``AUTOBOT_OLLAMA_PORT``); only the host is read from it.
4. ``OLLAMA_URL``, a legacy name, read like 1 and 2. It ranks below an explicit AutoBot host.
5. ``OLLAMA_HOST``, a legacy input. Ollama's own server reads this name as its BIND address, so it may be
   a bare host, ``host:port``, ``:port`` or a URL. A port it names (or its URL scheme implies) wins over a
   default ``AUTOBOT_OLLAMA_PORT``; any other ``AUTOBOT_OLLAMA_PORT`` wins over it.
6. Loopback.

A bind-all address (``0.0.0.0``, ``::``) is never dialed. In ``OLLAMA_HOST`` its port is still used, because a
server bound on all interfaces is reachable on loopback at that port. Credentials written in an address are not
supported: they are dropped, since the resolved URL is returned to the frontend (a kept LlamaIndex endpoint,
below, is not rebuilt and keeps them).

**The shipped default counts as unset.** An endpoint or URL that is ``http`` on ``127.0.0.1``, ``localhost`` or
``[::1]`` at port 11434 with no path is what the shipped env files and installers write, so it never beats a
configured host. Whether the field was set cannot tell those apart from a deliberate value, so the value decides.

The knowledge base's two LlamaIndex endpoints take the resolved URL by the same rule: one that is unset, or only the
shipped default, is filled with it; one set on purpose stays as written, any credentials in it included.
"""

from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from pydantic import Field, PrivateAttr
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
_DEFAULT_HOST_NAMES = (_DEFAULT_HOST, "localhost", "[::1]")
_SCHEME_PORTS = {"http": 80, "https": 443}  # what Ollama itself assumes for a URL without a port
_KNOWLEDGE_ENDPOINTS = {  # llm field -> its environment name
    "llamaindex_llm_endpoint": "AUTOBOT_LLAMAINDEX_LLM_ENDPOINT",
    "llamaindex_embedding_endpoint": "AUTOBOT_LLAMAINDEX_EMBEDDING_ENDPOINT",
}
#: The GPU route's ``config.yaml`` setting, read by :func:`route_ollama_url`.
GPU_ENDPOINT_SETTING = "backend.llm.ollama.gpu_endpoint"
#: Settings dialed as written, any credentials included.
_KEPT_AS_WRITTEN = (*_KNOWLEDGE_ENDPOINTS.values(), GPU_ENDPOINT_SETTING)


class OllamaAddressSettings(RedactedReprMixin, BaseSettings):
    """The raw inputs that have no other field; ``AUTOBOT_OLLAMA_HOST`` is the field ``vm.ollama``."""

    model_config = SettingsConfigDict(env_file=ssot_env_file(), env_file_encoding="utf-8", extra="ignore")

    legacy_host: str = Field(default="", alias="OLLAMA_HOST")
    client_url: str = Field(default="", alias="AUTOBOT_OLLAMA_URL")
    legacy_url: str = Field(default="", alias="OLLAMA_URL")
    #: The host ``AUTOBOT_OLLAMA_HOST`` chose, kept because ``vm.ollama`` is overwritten with the node.
    _chosen_host: str | None = PrivateAttr(default=None)


def without_blank_ollama_host(cls: type[BaseSettings], data: dict[str, object]) -> dict[str, object]:
    """``VMConfig``'s input without a blank ``AUTOBOT_OLLAMA_HOST``, so ``model_fields_set`` says if one was chosen."""
    alias = cls.model_fields["ollama"].alias
    return {key: value for key, value in data.items() if key.upper() != alias or str(value).strip()}


@dataclass(frozen=True)
class OllamaAddress:
    """A parsed Ollama address; ``host`` is ``None`` when the value only binds or only names a port."""

    scheme: str
    host: str | None
    port: int | None  # written in the value, or implied by its URL scheme
    written_port: int | None  # written in the value
    path: str  # API suffixes already removed
    has_userinfo: bool = False


@dataclass(frozen=True)
class OllamaTarget:
    """The URL clients dial, and the node (host and listening port) every other reader is given."""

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
        return OllamaAddress("http", f"[{host}]" if _is_dialable(host) else None, None, None, "")
    has_scheme = "://" in value
    parts = urlsplit(value if has_scheme else f"//{value}")
    scheme = parts.scheme.lower() or "http"
    written = parts.port
    port = written or (_SCHEME_PORTS.get(scheme) if has_scheme else None)
    host = parts.hostname or ""
    dialed = (f"[{host}]" if ":" in host else host) if _is_dialable(host) else None
    path = parts.path.rstrip("/")
    if path:
        path = ollama_base_url(path)  # takes a bare path too
    return OllamaAddress(scheme, dialed, port, written, path, "@" in parts.netloc)


def parse_ollama_address(value: str) -> OllamaAddress | None:
    """Parse a host, ``host:port`` or URL; ``None`` for a blank or unreadable value."""
    text = value.strip()
    if not text:
        return None
    try:
        return _split(text)
    except ValueError:
        return None


def _say_once(name: str, kind: str, message: str) -> None:
    """Warn once about a setting, by NAME only: its value may carry credentials."""
    log_once(logger, logging.WARNING, f"ollama-{kind}-{name}", "%s " + message + ".", name)


def _ignored(name: str, reason: str) -> None:
    _say_once(name, "ignored", f"is ignored: {reason}")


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
        if parsed.has_userinfo:
            kept = name in _KEPT_AS_WRITTEN  # those are sent as written, not rebuilt
            fate = "a kept endpoint is sent as written" if kept else "which are not supported; they are dropped"
            _say_once(name, "userinfo", f"carries credentials, {fate}")
        return parsed
    return None


def _render(scheme: str, host: str, port: int, path: str = "") -> str:
    return f"{scheme}://{host}:{port}{path}"


def _is_plain(address: OllamaAddress) -> bool:
    """True for plain ``http`` with no path: an Ollama node itself, not a gateway in front of one."""
    return address.scheme == "http" and not address.path


def _primary_host(value: str) -> str | None:
    """The host ``AUTOBOT_OLLAMA_HOST`` names; ``None`` when blank or unusable."""
    name = "AUTOBOT_OLLAMA_HOST"
    parsed = _accepted(name, value)
    if parsed is None:
        return None
    if parsed.host is None:
        _ignored(name, "it names no dialable host")
    elif parsed.port or parsed.path or parsed.scheme != "http":
        _say_once(name, "extra", "is a host: only its host is used, set AUTOBOT_OLLAMA_PORT or AUTOBOT_OLLAMA_URL")
    return parsed.host


def _legacy_node(config: AutoBotConfig, default_port: int) -> OllamaTarget:
    """The legacy ``OLLAMA_HOST``, else loopback."""
    port = config.port.ollama
    legacy = _accepted("OLLAMA_HOST", config.ollama_inputs.legacy_host)
    if legacy is None:
        return OllamaTarget(_render("http", _DEFAULT_HOST, port), _DEFAULT_HOST, port)
    default = port == default_port
    if default and _is_plain(legacy) and legacy.written_port:
        port = legacy.written_port
    dialed = legacy.port if default and legacy.port else port  # the https-implied port counts for the URL
    name = legacy.host or _DEFAULT_HOST  # a bind address is reached on loopback, at the port the value implies
    host = name if _is_plain(legacy) and dialed == port else _DEFAULT_HOST
    return OllamaTarget(_render(legacy.scheme, name, dialed, legacy.path), host, port)


def _configured_node(config: AutoBotConfig, default_port: int) -> OllamaTarget:
    """The node ``AUTOBOT_OLLAMA_HOST``, ``OLLAMA_URL`` or ``OLLAMA_HOST`` names, and the URL that value dials."""
    written, port = config.vm.ollama, config.port.ollama
    # a blank variable is not in the set, so an explicit loopback and no choice stay apart
    chosen = written != _DEFAULT_HOST or "ollama" in config.vm.model_fields_set
    host = _primary_host(written) if chosen else None
    if host:
        return OllamaTarget(_render("http", host, port), host, port)
    node = _legacy_node(config, default_port)
    return _over_node(config, "OLLAMA_URL", config.ollama_inputs.legacy_url, node, default_port) or node


def _named_address(name: str, value: str, node_port: int, default_port: int) -> tuple[str, OllamaAddress] | None:
    """The URL an endpoint or URL setting dials; ``None`` when unusable or only the shipped default."""
    parsed = _accepted(name, value)
    if parsed is None:
        return None
    if parsed.host is None:
        _ignored(name, "it names no dialable host")
        return None
    url = _render(parsed.scheme, parsed.host, parsed.port or node_port, parsed.path)
    if url in {_render("http", host, default_port) for host in _DEFAULT_HOST_NAMES}:
        return None
    return url, parsed


def configured_ollama_url(config: AutoBotConfig, value: object, name: str, port: int | None = None) -> str | None:
    """The URL the setting *name* (a ``config.yaml`` key) dials; ``None`` when blank, unusable or a shipped default.

    *port* is used by a value that is a bare host or scheme-less without one; it defaults to the node's port.
    """
    if not isinstance(value, str):
        return None
    default_port = int(type(config.port).model_fields["ollama"].default)
    named = _named_address(name, value, port or config.port.ollama, default_port)
    return named[0] if named else None


def route_ollama_url(config: AutoBotConfig, value: object, name: str) -> str | None:
    """The URL the per-route setting *name* (``gpu_endpoint``) dials; ``None`` when blank or unusable, with a warning.

    A route's value is never "only the default": someone wrote it for that route. One written with a scheme is
    dialed as written, credentials included. Without a scheme it is ``http``, on the node's port if it names none.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    parsed = _accepted(name, text)
    if parsed is None:
        return None
    if parsed.host is None:  # a bind-all address, or only a port
        _ignored(name, "it names no dialable host")
        return None
    if "://" in text:
        return ollama_base_url(text)
    if parsed.port:
        return ollama_base_url(f"http://{text}")
    userinfo, at, _ = urlsplit(f"//{text}").netloc.rpartition("@")  # kept as written, as with a port
    return _render("http", f"{userinfo}{at}{parsed.host}", config.port.ollama, parsed.path)


def dial_address(url: str) -> tuple[str, int]:
    """The host and port a resolved Ollama URL dials, as a socket takes them (an IPv6 host without brackets)."""
    parsed = parse_ollama_address(url)
    if parsed is None or parsed.host is None or parsed.port is None:
        raise ValueError("not a dialable Ollama URL")
    return parsed.host.strip("[]"), parsed.port


def _over_node(
    config: AutoBotConfig, name: str, value: str, node: OllamaTarget, default_port: int
) -> OllamaTarget | None:
    """The target when the address setting *name* wins over *node*; ``None`` when it names nothing dialable."""
    named = _named_address(name, value, config.port.ollama, default_port)
    if not named:
        return None
    url, address = named
    is_node = _is_plain(address) and (address.port or config.port.ollama) == node.port
    return OllamaTarget(url, address.host if is_node and address.host else node.host, node.port)


def resolve_ollama_address(config: AutoBotConfig) -> OllamaTarget:
    """The URL to dial and the node, by the contract in the module docstring."""
    default_port = int(type(config.port).model_fields["ollama"].default)
    node = _configured_node(config, default_port)
    for name, value in (
        ("AUTOBOT_OLLAMA_ENDPOINT", config.llm.ollama_endpoint),
        ("AUTOBOT_OLLAMA_URL", config.ollama_inputs.client_url),
    ):
        if target := _over_node(config, name, value, node, default_port):
            return target
    return node


def _fill_knowledge_endpoints(config: AutoBotConfig, url: str) -> None:
    """Give *url* to each knowledge-base endpoint that nobody chose."""
    default_port = int(type(config.port).model_fields["ollama"].default)
    for field, name in _KNOWLEDGE_ENDPOINTS.items():
        if not _named_address(name, getattr(config.llm, field), config.port.ollama, default_port):
            setattr(config.llm, field, url)


def chosen_ollama_host(config: AutoBotConfig) -> str | None:
    """The host ``AUTOBOT_OLLAMA_HOST`` names (environment or ``.env``), also when it equals the default.

    None when it is blank, absent or unusable.
    """
    return config.ollama_inputs._chosen_host


def apply_ollama_address(config: AutoBotConfig) -> None:
    """Write the URL to dial and the node to the fields their readers use."""
    if "ollama" in config.vm.model_fields_set:  # read before the node is written over it
        config.ollama_inputs._chosen_host = _primary_host(config.vm.ollama)
    target = resolve_ollama_address(config)
    config.vm.ollama, config.port.ollama = target.host, target.port
    config.llm.ollama_endpoint = target.url  # ``ollama_url`` and the per-model and per-provider defaults
    _fill_knowledge_endpoints(config, target.url)
