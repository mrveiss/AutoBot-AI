# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Confirming a workspace hold this worker already has, without ever taking one (#23221).

Part of ``session_workspace``, split out only to keep that module under the file-size ceiling: it reads the
same per-worker state (``_generations``, ``_owner_lock``) under the same lock invariant, so it imports those
names directly rather than through a public accessor that would exist for this one caller.
"""

from typing import Any, Optional

from llc.services.workspace_lease import WorkspaceHolderReleased

from .session_workspace import (
    GENERIC_REFUSAL,
    _confirm_known,
    _generations,
    _owner_lock,
    _unavailable,
    _workspaces_root,
    owner_key,
    require_chat_owner,
)
from .workspace_fence import FENCED_REFUSAL


def refusal_text(exc: Exception) -> str:
    """What a client is told when a command was refused: one of two fixed texts, never the exception's (#17601)."""
    return f"command not run: {FENCED_REFUSAL if str(exc) == FENCED_REFUSAL else GENERIC_REFUSAL}"


async def confirm_hold(
    chat_history_manager: Any,
    conversation_id: Optional[str],
    caller: Optional[str],
    principal_id: Optional[str],
    holder: str,
) -> None:
    """Confirm a hold this worker already has, never taking one: ``WorkspaceUnavailable`` if it has none or lost it.

    For writes that must not create a lease or a shell (restored history, #23221). Carries the generation, so a fenced
    holder gets the fixed refusal and its commands are stopped.
    """
    if conversation_id:
        await require_chat_owner(chat_history_manager, conversation_id, caller)
    owner = owner_key(conversation_id, principal_id)
    async with _owner_lock(owner):  # read under the lock: a fence and a fresh grant during the wait must be seen
        known = next(((k, g) for (k, h), g in _generations.items() if h == holder and k[1] == owner), None)
        if known is None:
            raise _unavailable(f"{holder} holds no workspace of {owner} to confirm")
        try:
            await _confirm_known(known[0], _workspaces_root(), holder, known[1])
        except WorkspaceHolderReleased:
            _generations.pop((known[0], holder), None)
            raise _unavailable(f"the hold of {holder} on {owner} was closed on another worker") from None
