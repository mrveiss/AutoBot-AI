# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Health probe: is everything here that reading scanned pages needs? (#14511)

Text recognition needs two Python packages and a system program, and each is allowed to be missing (#13885): the
document then keeps its scanned pages unread. "degraded", not "down": everything else works. Text recognition that is
switched off is ``not_applicable``. The probe names no path and no text of an exception.
"""

from __future__ import annotations

import asyncio

from fastapi import Request

from api.system_health import ComponentHealth, KnownProbes, register_health_probe
from autobot_shared.single_flight import SingleFlight
from media.document.ocr import ocr_enabled, ocr_environment_report

#: One look at a time. The program may hang, and a request that gives up does not end the thread that waits for it.
_looks: SingleFlight[KnownProbes, dict] = SingleFlight()


@register_health_probe(KnownProbes.OCR)
async def probe_ocr(request: Request | None = None) -> ComponentHealth:
    """What ``ocr_environment_report`` found, read in a thread: it starts the program to ask for its languages."""
    if not ocr_enabled():
        detail = "text recognition is switched off by configuration"
        return ComponentHealth(name=KnownProbes.OCR, status="not_applicable", detail=detail)
    report = await _looks.run(KnownProbes.OCR, lambda: asyncio.to_thread(ocr_environment_report))
    data = {"dpi": report["dpi"], "max_pages": report["max_pages"], "custom_program": bool(report["tesseract_cmd"])}
    if not report["available"]:
        detail = f"scanned pages cannot be read: {report['reason']}"
        return ComponentHealth(name=KnownProbes.OCR, status="degraded", detail=detail, data=data)
    return ComponentHealth(name=KnownProbes.OCR, status="ok", data=data)
