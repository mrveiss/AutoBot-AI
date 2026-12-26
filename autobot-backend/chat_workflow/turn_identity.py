# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who a chat turn belongs to, read from the turn's own context (#23822).

``session.metadata`` is one object for every turn of a chat session, so a value read back from it after an ``await``
can be another turn's. The carrier here is the one that already exists: the verified keys ``apply_auth_role`` writes
into the turn's context (``session_role.overlay_verified_identity``), never the request body's ``user_id`` /
``tenant_id`` / ``org_id``.
"""

from __future__ import annotations

from typing import Any, List, Mapping

from autobot_shared.ai_lines import VERIFIED_COMPANY_KEY, VERIFIED_USER_KEY
from autobot_shared.async_compat import fire_and_forget


def turn_identity(context: Mapping[str, Any] | None) -> tuple[str, str]:
    """``(user_id, company_id)`` verified for this turn; ``""`` for what it has none of."""
    values = context or {}
    return str(values.get(VERIFIED_USER_KEY) or ""), str(values.get(VERIFIED_COMPANY_KEY) or "")


def turn_kb_principal(context: Mapping[str, Any] | None):
    """The principal this turn reads the knowledge base as; ``SYSTEM_SCOPE`` when it has no user."""
    from knowledge.search_filters import principal_for_identity

    return principal_for_identity(*turn_identity(context))


def start_stop_hook(
    manager: Any,
    session_id: str,
    message: str,
    response: str,
    context: Mapping[str, Any] | None,
    workflow_messages: List[Any],
) -> None:
    """Start the stop hook of one completed turn of the older chat path, without blocking it.

    The turn is saved under the verified user of its own *context*; the company is the tenant of what is saved.
    """
    user_id, company_id = turn_identity(context)
    turn = len([m for m in workflow_messages if m.type == "response"])
    hook = manager._fire_stop_hook(session_id, message, response, user_id or None, turn, company_id or None)
    fire_and_forget(hook, name=f"chat-stop-hook:{session_id}")


def start_pre_compact_hook(manager: Any, session: Any, context: Mapping[str, Any] | None, model_name: str) -> None:
    """Start the pre-compact hook of one turn without blocking it.

    The snapshot belongs to the verified user of the turn's own *context*, not of the shared session.
    """
    hook = manager._fire_pre_compact_hook(
        session_id=session.session_id,
        conversation_history=session.conversation_history or [],
        user_id=turn_identity(context)[0],
        model_name=model_name,
    )
    fire_and_forget(hook, name=f"chat-pre-compact-hook:{session.session_id}")
