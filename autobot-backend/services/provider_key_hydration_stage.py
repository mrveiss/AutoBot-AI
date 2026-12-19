# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Hydration-stage tagging for the provider-key vault (#21089; extracted from provider_key_vault.py, #23169).

Each hydration step is awaited through :func:`staged`, so an exception carries the stage that raised it, and
the vault-unreachable log can name where hydration failed.
"""

STAGE_ATTR = "vault_hydration_stage"
STAGE_OPEN_SESSION = "open session"
STAGE_LIST = "list"
STAGE_REGISTER = "register dependency"
STAGE_READ = "read"


async def staged(stage: str, awaitable):
    """Await one hydration step; an exception leaves it carrying the stage that raised it (#21089)."""
    try:
        return await awaitable
    except Exception as exc:
        if not hasattr(exc, STAGE_ATTR):
            try:
                setattr(exc, STAGE_ATTR, stage)
            except AttributeError:  # a slotted exception cannot carry it: the log names the default stage
                pass
        raise
