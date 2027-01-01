# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Startup registration of the speech providers (GH#10128, #23678).

Its own step, not part of the transcriber's: voice commands use the providers whether or not the transcriber
is enabled.
"""

import asyncio

from autobot_shared.logging_manager import get_logger
from services.tts_worker_setup import report_speech_output_setup

logger = get_logger(__name__)


async def register_speech_providers() -> None:
    """Register the speech providers, off the event loop. A failure is logged and startup goes on."""
    report_speech_output_setup()  # #19866: an installation without a speech worker says so at startup
    try:
        await asyncio.to_thread(__import__, "voice_processing.providers.registry_init")  # #23409: importing registers
        from voice_processing.providers.registry_init import initialize_providers  # cached: the thread imported it

        await asyncio.to_thread(initialize_providers)  # idempotent; is_configured reads the vault, so off the loop
        logger.info("Speech provider registry initialized")
    except Exception as exc:
        logger.error("Speech provider registry init failed at startup: %s", exc)
