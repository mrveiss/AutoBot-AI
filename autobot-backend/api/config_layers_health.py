# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Health probe: did every config file this process loads get applied? (#18843)

Registers under ``KnownProbes.CONFIG_LAYERS``. "degraded", not "down": the platform runs, but on
the defaults of whatever the rejected file would have set. The health endpoint is public, so the
detail carries the file name and the error type only; the path and the message are in the log.

Each worker process loads config for itself, so the probe first lets this worker's manager reload a
stale config. Any worker's answer is then at most one ``ConfigManager.CACHE_DURATION`` old.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import Request

from api.system_health import ComponentHealth, KnownProbes, register_health_probe
from config.loader import config_layer_failures
from config.manager import get_config_manager


@register_health_probe(KnownProbes.CONFIG_LAYERS)
async def _config_layers_health_probe(request: Request | None = None) -> ComponentHealth:
    reload_error: ValueError | None = None
    try:
        await asyncio.to_thread(get_config_manager().get, "backend")  # any read reloads a stale config
    except ValueError as e:
        reload_error = e  # logged by load_configuration; recorded below only when a settings file caused it
    failures = config_layer_failures()
    if reload_error is not None and not failures:
        detail = f"config reload failed ({type(reload_error).__name__}); the backend log names the cause"
        return ComponentHealth(name=KnownProbes.CONFIG_LAYERS, status="degraded", detail=detail)
    if not failures:
        return ComponentHealth(name=KnownProbes.CONFIG_LAYERS, status="ok")
    named = ", ".join(sorted(f"{Path(path).name} ({error})" for path, error in failures.items()))
    detail = f"config file not applied: {named}; the backend log names the cause"
    return ComponentHealth(name=KnownProbes.CONFIG_LAYERS, status="degraded", detail=detail)
