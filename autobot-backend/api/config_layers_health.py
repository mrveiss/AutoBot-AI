# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Health probe: did every config file this process loads get applied? (#18843)

Registers under ``KnownProbes.CONFIG_LAYERS``. "degraded", not "down": the platform runs, but on
the defaults of whatever the rejected file would have set. The health endpoint is public, so the
detail carries the file name and the error type only; the path and the message are in the log.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import Request

from api.system_health import ComponentHealth, KnownProbes, register_health_probe
from config.loader import config_layer_failures


@register_health_probe(KnownProbes.CONFIG_LAYERS)
async def _config_layers_health_probe(request: Request | None = None) -> ComponentHealth:
    failures = config_layer_failures()
    if not failures:
        return ComponentHealth(name=KnownProbes.CONFIG_LAYERS, status="ok")
    named = ", ".join(sorted(f"{Path(path).name} ({error})" for path, error in failures.items()))
    detail = f"config file not applied: {named}; the backend log names the cause"
    return ComponentHealth(name=KnownProbes.CONFIG_LAYERS, status="degraded", detail=detail)
