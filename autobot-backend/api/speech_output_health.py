# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Health probe: has this installation a speech worker (#19866)?

Without one it is ``not_applicable`` with the reason and what to do: a choice of the installation, not a fault.
With one it is ``idle``: the probe does not contact the worker, so it claims nothing about it.
"""

from fastapi import Request

from api.system_health import ComponentHealth, KnownProbes, register_health_probe
from autobot_shared.ssot_config import config
from services.tts_worker_setup import NO_WORKER_REASON, SETUP_ACTION


@register_health_probe(KnownProbes.SPEECH_OUTPUT)
async def probe_speech_output(request: Request | None = None) -> ComponentHealth:
    """What the configuration says about the speech worker."""
    if not config.tts_worker_url:
        detail = f"speech output is not installed: {NO_WORKER_REASON}. {SETUP_ACTION}"
        return ComponentHealth(name=KnownProbes.SPEECH_OUTPUT, status="not_applicable", detail=detail)
    detail = "a speech worker is configured; this check does not contact it"
    return ComponentHealth(name=KnownProbes.SPEECH_OUTPUT, status="idle", detail=detail)
