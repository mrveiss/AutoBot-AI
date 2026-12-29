# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Ollama origins chat posts to are internal origins (#23502).

``capped_llm_post`` sends the chat request under ``EGRESS_POLICY``, which admits only origins in
:mod:`autobot_shared.egress_allowlist` and demands a public address of anything else. The chat endpoint is
server-chosen, but is not always the SSOT ``ollama_url``: the address the config manager's own resolution chooses
(#18357), its ``backend.llm.ollama.endpoint`` and ``gpu_endpoint``, and the SLM-discovered Ollama host reach it too.
This provider lists those, and no address the resolution passes over, so chat keeps working on a private-network
deployment; the SSOT ``ollama_gpu_endpoint`` is a static origin there.

The origins are a synchronous source (:func:`register_internal_origin_source`): they are read on every check and
never cached, so a config reload or a new discovery is seen by the very next check.

Every origin is shaped by :func:`autobot_shared.egress_allowlist.strict_origin`. Nothing here makes a network
call: the config manager and the config registry are read from memory, and the discovered host is the one
:func:`discover_ollama_url` last returned (SLM or its cache). With no SLM answer it returns nothing and chat
dials the configured address.
"""

from __future__ import annotations

import threading
from typing import Any, List, Optional

from autobot_shared.egress_allowlist import register_internal_origin_source, strict_origin
from autobot_shared.logging_manager import get_logger
from autobot_shared.plugin_attribution import registering_for_host
from autobot_shared.ssot_config import config
from config.model_config import ModelConfigMixin
from config.registry import ConfigRegistry
from config.service_config import ServiceConfigMixin
from dependencies import provide_config_manager

from .outbound_url import _normalize_outbound_url

logger = get_logger(__name__)

SLM_OLLAMA_SERVICE = "ollama"

_state_lock = threading.Lock()
_discovered_origin: Optional[str] = None  # the strict origin of the last URL discover_ollama_url returned


def _request_origin(url: object) -> Optional[str]:
    """Strict origin of *url* as the request path will send it: through the same ``0.0.0.0`` -> loopback rewrite."""
    return strict_origin(_normalize_outbound_url(url)) if isinstance(url, str) else None


#: Tiers of ``get_host`` / ``get_port`` that ``config.yaml`` leaves to the config registry, as its memory holds them.
_REGISTRY_TIERS = {
    "infrastructure.hosts.ollama": ("vm.ollama", lambda: config.vm.ollama),
    "infrastructure.ports.ollama": ("port.ollama", lambda: config.port.ollama),
}


def _without_credentials(value: Any) -> Any:
    """*value* with every string holding ``@`` blanked, at any depth of its dicts."""
    if isinstance(value, dict):
        return {key: _without_credentials(item) for key, item in value.items()}
    return None if isinstance(value, str) and "@" in value else value


class _LoadedConfig(ModelConfigMixin, ServiceConfigMixin):
    """Chat's own endpoint resolution over what is in memory: it never reloads, writes or asks Redis.

    Only where a value is read from differs; the order is the mixins'.
    """

    def __init__(self, manager: Any, credentials: bool = True) -> None:
        self._manager = manager
        self._credentials = credentials

    def get_nested(self, path: str, default: Any = None) -> Any:
        value = self._manager.get_nested_loaded(path, default)
        if path not in _REGISTRY_TIERS:
            return value if self._credentials else _without_credentials(value)
        key, fallback = _REGISTRY_TIERS[path]
        value = value or ConfigRegistry.peek(key, fallback())
        if self._credentials or _without_credentials(value) == value:
            return value
        return fallback()  # not empty: get_host / get_port would then ask the registry, which holds the same value


def _resolved_url(manager: Any) -> Optional[str]:
    """The default address chat's resolution chooses now (#18357).

    None when a value carrying credentials decided it: the request path drops them, and that origin is not trusted.
    """
    url = _LoadedConfig(manager)._resolve_default_ollama_endpoint()
    return url if url == _LoadedConfig(manager, credentials=False)._resolve_default_ollama_endpoint() else None


def _config_origins() -> List[str]:
    """Request-path origins of what chat dials: its resolution, its other routes and the SSOT Ollama URLs.

    ``backend.llm.ollama.endpoint`` is what chat falls back to when routing fails, ``gpu_endpoint`` serves the GPU
    models, and the SSOT ``ollama_url`` and ``ollama_gpu_endpoint`` are the last fallbacks. All are rewritten on the
    way out, so their rewritten origin is what must be internal.
    """
    # loaded config only: this runs on every egress check, where a stale-cache reload would block (#23502)
    manager = provide_config_manager()
    ollama_cfg = manager.get_nested_loaded("backend.llm.ollama", {}) or {}
    urls = [
        ollama_cfg.get("endpoint"),
        ollama_cfg.get("gpu_endpoint"),
        config.ollama_url,
        config.llm.ollama_gpu_endpoint,
    ]
    try:
        urls.append(_resolved_url(manager))
    except Exception as exc:  # the other routes stay trusted: chat falls back to them
        logger.warning("Ollama endpoint resolution failed for the egress allowlist: %s", exc)
    return [origin for origin in map(_request_origin, urls) if origin]


def _ollama_origins() -> List[str]:
    """The source: the config-manager origins plus the discovered one; a failing config read keeps the latter."""
    origins: List[str] = []
    try:
        origins += _config_origins()
    except Exception as exc:
        logger.warning("Ollama endpoint config unreadable for the egress allowlist: %s", exc)
    with _state_lock:
        if _discovered_origin:
            origins.append(_discovered_origin)
    return origins


async def discover_ollama_url() -> str:
    """``discover_service("ollama")`` as the request path sends it; its origin becomes internal at once."""
    from services.slm_client import discover_service

    global _discovered_origin
    url = _normalize_outbound_url(await discover_service(SLM_OLLAMA_SERVICE))
    with _state_lock:
        _discovered_origin = _request_origin(url)
    return url


with registering_for_host():  # the base's, whichever code imported this first (#17459)
    register_internal_origin_source(_ollama_origins)
