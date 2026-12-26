# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Hydration-stage tagging for the provider-key vault (#21089; extracted from provider_key_vault.py, #23169).

Each hydration step runs inside :func:`at_stage` (or is awaited through :func:`staged`), so an exception carries
the stage that raised it, and the vault-unreachable log can name where hydration failed.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

STAGE_ATTR = "vault_hydration_stage"
STAGE_OPEN_SESSION = "open session"
STAGE_LIST = "list"
STAGE_REGISTER = "register dependency"
STAGE_READ = "read"
STAGE_PREPARE = "prepare decryption"
STAGE_PUBLISH = "publish cache"
STAGE_AFTER_OPEN = "after open: hydrate or close session"  # what no step claimed: closing the session, above all


@contextmanager
def at_stage(stage: str) -> Iterator[None]:
    """Run one hydration step; an exception leaves it carrying the stage that raised it (#21089, #21156)."""
    try:
        yield
    except Exception as exc:
        if not hasattr(exc, STAGE_ATTR):
            try:
                setattr(exc, STAGE_ATTR, stage)
            except AttributeError:  # a slotted exception cannot carry it: the log names the default stage
                pass
        raise


async def staged(stage: str, awaitable):
    """Await one hydration step inside :func:`at_stage`."""
    with at_stage(stage):
        return await awaitable
