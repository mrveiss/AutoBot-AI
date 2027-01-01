# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What is said when this installation has no speech worker (#19866).

A blank ``AUTOBOT_TTS_WORKER_HOST`` means there is none, and ``config.tts_worker_url`` is then empty. A loopback host
is a worker like any other. Without one the voice routes and the voice socket call nothing, and nothing else speaks in
its place.
"""

import logging

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.ssot_config import config

logger = get_logger(__name__)

#: What an administrator does about an installation without a speech worker.
SETUP_ACTION = "Run a speech worker and set AUTOBOT_TTS_WORKER_HOST to its host (INSTALL.md, Speech output)."
#: Why there is none.
NO_WORKER_REASON = "AUTOBOT_TTS_WORKER_HOST is blank"


class TTSWorkerUnavailable(RuntimeError):
    """The worker answered with a server error (HTTP 5xx): the worker is at fault, not the request (#17783).

    The only worker failure a caller may answer with a different voice; every other ``RuntimeError`` is the
    caller's request being refused and must surface.
    """


class TTSWorkerNotConfigured(TTSWorkerUnavailable):
    """This installation has no speech worker, so none was called (#19866)."""


def require_worker_url(url: str) -> str:
    """*url*, or ``TTSWorkerNotConfigured`` when it is empty."""
    if not url:
        raise TTSWorkerNotConfigured(f"No speech worker: {NO_WORKER_REASON}. {SETUP_ACTION}")
    return url


def report_speech_output_setup() -> None:
    """Tell the administrator, once per process, that there is no speech worker and what to do."""
    if not config.tts_worker_url:
        log_once(
            logger,
            logging.WARNING,
            "speech-output-not-installed",
            "Speech output is not installed: %s. %s",
            NO_WORKER_REASON,
            SETUP_ACTION,
        )
