# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Automatic memory-graph writes that are switched off (#13840).

These entries stay off until each is found by its exact id and is removed together with its chat, user or
secret. Held: the conversation entry (create and append), the user, the chat session, the secret, the
session activity, the extraction from a conversation and the memory task's write from a turn, each marked
:func:`held_write`, and the initializer's conversation migration, marked :func:`held_migration`. No setting
turns one on. The change that meets that condition removes the decorator.
"""

import functools
from typing import Any, Awaitable, Callable, Dict

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

HELD_CONDITION = (
    "these entries stay off until each is found by its exact id and is removed together with its chat, user or secret"
)


def held_write(writer: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Replace a graph writer with one that stores nothing and returns None."""

    @functools.wraps(writer)
    async def _held(*args: Any, **kwargs: Any) -> None:
        logger.debug("Memory graph write %s is off (#13840)", writer.__name__)

    return _held


def held_migration(migrate: Callable[..., Dict[str, Any]]) -> Callable[..., Dict[str, Any]]:
    """Replace the conversation migration with one that stores nothing and says why."""

    @functools.wraps(migrate)
    def _held(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"status": "held", "message": f"Conversation migration is off (#13840): {HELD_CONDITION}"}

    return _held
