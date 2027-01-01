# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Hand freed heap pages back to the operating system, where the C library can do that (#3165, #20097)."""

from __future__ import annotations

import ctypes

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def return_free_heap() -> None:
    """``malloc_trim(0)`` on glibc; nothing on a platform without it. Never raises."""
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError) as exc:  # no glibc, or one without the call
        logger.debug("malloc_trim is not available: %s", type(exc).__name__)
