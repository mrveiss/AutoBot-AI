# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Retry backoff arithmetic (#23428: moved out of ``ssot_constants``, a constants module, into its own home)."""


def exponential_backoff_delay(attempt: int, base: float = 2.0, cap: float = 60.0) -> float:
    """Return capped exponential backoff delay in seconds."""
    return min(base**attempt, cap)
