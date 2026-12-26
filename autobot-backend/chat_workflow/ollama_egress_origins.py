# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Ollama origins chat posts to are internal origins (#23502).

``capped_llm_post`` sends the chat request under ``EGRESS_POLICY``, which admits only origins in
:mod:`autobot_shared.egress_allowlist` and demands a public address of anything else. The chat endpoint is
server-chosen, but is not always the SSOT ``ollama_url``: the config manager's ``backend.llm.ollama.endpoint``
and ``gpu_endpoint``, its legacy ``local.providers`` endpoint and ``infrastructure.hosts.ollama`` (#18357), and the
SLM-discovered Ollama host reach it too. This provider lists those so chat keeps
working on a private-network deployment; the SSOT ``ollama_gpu_endpoint`` is a static origin there.

The origins are a synchronous source (:func:`register_internal_origin_source`): they are read on every check and
never cached, so a config reload or a new discovery is seen by the very next check.

Every origin is shaped by :func:`autobot_shared.egress_allowlist.strict_origin`. Nothing here makes a network
call: the config manager is in memory, and the discovered host is the one :func:`discover_ollama_url` last
returned, from whichever source answered (SLM, cache or the ``OLLAMA_URL`` env fallback).
"""

from __future__ import annotations

import threading
from typing import Any, List, Optional

from autobot_shared.egress_allowlist import register_internal_origin_source, strict_origin
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.ssot_ollama_host import configured_ollama_url
from dependencies import provide_config_manager

from .outbound_url import _normalize_outbound_url

logger = get_logger(__name__)

SLM_OLLAMA_SERVICE = "ollama"

_state_lock = threading.Lock()
_discovered_origin: Optional[str] = None  # the strict origin of the last URL discover_ollama_url returned


def _request_origin(url: object) -> Optional[str]:
    """Strict origin of *url* as the request path will send it: through the same ``0.0.0.0`` -> loopback rewrite."""
    return strict_origin(_normalize_outbound_url(url)) if isinstance(url, str) else None


def _dialled_form(value: object, name: str, port: object = None) -> Optional[str]:
    """What the request path dials for the ``config.yaml`` setting *name*: a bare host gets its scheme and port.

    Nothing for a value carrying credentials: the request path drops them, and that origin is not trusted here.
    """
    if "@" in str(value):
        return None
    return configured_ollama_url(config, value, name, int(port) if str(port or "").isdigit() else None)


def _dialled_config_urls(manager: Any) -> List[Optional[str]]:
    """The addresses ``ModelConfigMixin._resolve_ollama_endpoint`` can choose from the loaded config (#18357)."""
    legacy = "backend.llm.local.providers.ollama.endpoint"
    hosts, ports = "infrastructure.hosts.ollama", "infrastructure.ports.ollama"
    flat = "backend.llm.ollama.endpoint"
    host = manager.get_nested_loaded(hosts)
    return [
        _dialled_form(manager.get_nested_loaded(flat), flat),
        _dialled_form(manager.get_nested_loaded(legacy), legacy),
        _dialled_form(host, hosts, manager.get_nested_loaded(ports)),
        _dialled_form(host, hosts),  # the port variable wins over the one in config.yaml
    ]


def _config_origins() -> List[str]:
    """Request-path origins of the config manager's Ollama addresses and the SSOT Ollama URLs.

    The SSOT ``ollama_url`` is the request path's fallback endpoint and ``ollama_gpu_endpoint`` its GPU twin; both
    are rewritten on the way out like the config values, so their rewritten origin is what must be internal.
    """
    # loaded config only: this runs on every egress check, where a stale-cache reload would block (#23502)
    manager = provide_config_manager()
    ollama_cfg = manager.get_nested_loaded("backend.llm.ollama", {}) or {}
    urls = (
        *_dialled_config_urls(manager),
        ollama_cfg.get("endpoint"),
        ollama_cfg.get("gpu_endpoint"),
        config.ollama_url,
        config.llm.ollama_gpu_endpoint,
    )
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


register_internal_origin_source(_ollama_origins)
