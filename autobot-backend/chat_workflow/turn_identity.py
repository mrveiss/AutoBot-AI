# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who a chat turn belongs to, read from the turn's own context (#23822).

``session.metadata`` is one object for every turn of a chat session, so a value read back from it after an ``await``
can be another turn's. The carrier here is the one that already exists: the verified keys ``apply_auth_role`` writes
into the turn's context (``session_role.overlay_verified_identity``), never the request body's ``user_id`` /
``tenant_id`` / ``org_id``.

A resume overlays the context with whoever answered the pause, so the chat graph also keeps ``turn_asker``: the same
verified keys as they were when the turn began. The turn is saved under the person who asked.
"""

from __future__ import annotations

from typing import Any, List, Mapping

from autobot_shared.ai_lines import VERIFIED_COMPANY_KEY, VERIFIED_USER_KEY
from autobot_shared.async_compat import fire_and_forget
from chat_workflow.models import filter_internal_prompts

#: Context key of a turn that must leave nothing behind (the live eval's throwaway turns): the stop hook is not run.
#: A request that sets it only stops its own turn being saved.
EPHEMERAL_TURN_KEY = "ephemeral_turn"


def turn_identity(context: Mapping[str, Any] | None) -> tuple[str, str]:
    """``(user_id, company_id)`` verified for this turn; ``""`` for what it has none of."""
    values = context or {}
    return str(values.get(VERIFIED_USER_KEY) or ""), str(values.get(VERIFIED_COMPANY_KEY) or "")


def turn_kb_principal(context: Mapping[str, Any] | None):
    """The principal this turn reads the knowledge base as; ``SYSTEM_SCOPE`` when it has no user."""
    from knowledge.search_filters import principal_for_identity

    return principal_for_identity(*turn_identity(context))


def asker_state(state: Mapping[str, Any]) -> dict:
    """The graph state update recording who began this turn; written every turn, so none is inherited."""
    user_id, company_id = turn_identity(state.get("context"))
    asker = {VERIFIED_USER_KEY: user_id, VERIFIED_COMPANY_KEY: company_id}
    if (state.get("context") or {}).get(EPHEMERAL_TURN_KEY):
        asker[EPHEMERAL_TURN_KEY] = True
    return {"turn_asker": asker}


def start_stop_hook(
    manager: Any,
    session_id: str,
    message: str,
    response: str,
    identity: Mapping[str, Any] | None,
    workflow_messages: List[Any],
) -> None:
    """Start the stop hook of one completed turn, without blocking it. Both chat paths save through here.

    *identity* is the turn's context, or the graph's ``turn_asker``. The company is the tenant of what is saved.
    Echoed internal prompts are filtered from *response* here: the graph path hands it over unfiltered.
    """
    if (identity or {}).get(EPHEMERAL_TURN_KEY):
        return
    user_id, company_id = turn_identity(identity)
    turn = len([m for m in workflow_messages if m.type == "response"])
    reply = filter_internal_prompts(response)
    hook = manager._fire_stop_hook(session_id, message, reply, user_id or None, turn, company_id or None)
    fire_and_forget(hook, name=f"chat-stop-hook:{session_id}")
