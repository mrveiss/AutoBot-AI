# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stores older MCP client tokens as a digest, only behind an approved request (#22818, #17038).

An administrator proposes it (``api/mcp_token_admin.py``). Once approved, every token that is in the older form at
that moment is moved, each in one transaction. A run that stops part-way leaves the rest in the older form, where
they keep working; a new proposal picks them up, and a token that was moved is not touched again. One audit row is
written before the first change and one after the last, or when the run stops. The second names the ids of the tokens
by outcome, so a run that stops says which ones were moved; neither holds a secret.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from services.approval_execution import (
    ActionRefused,
    add_system_comment,
    register_post_approval_action,
    verified_decider,
)
from services.audit.outcome import FAILED, SUCCESS, record_control_attempt, record_control_outcome
from services.audit.taxonomy import AuditAction
from services.mcp_client_tokens import older_form_ids, rekey_token

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "mcp_tokens_rekey"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.mcp_token_admin"
RESOURCE = "MCP client tokens"


async def _rekey_all(done: dict[str, list[str]]) -> None:
    """Move every token that is in the older form now; each id goes into *done* under its outcome at once."""
    if (redis := await get_async_redis_client(database="main")) is None:
        raise ConnectionError("Redis is unavailable")
    for token_id in await older_form_ids(redis):
        done[await rekey_token(redis, token_id)].append(token_id)


async def execute_mcp_token_rekey(approval: "Approval", session: "AsyncSession") -> None:
    """Re-key the older tokens once approved; raises when it did not finish, so the approval reports it."""
    if (decider := verified_decider(approval)) is None:
        raise ActionRefused(f"approval {approval.id} names no verified decider; no token was changed")
    attempt = await record_control_attempt(
        AuditAction.MCP_TOKENS_REKEY.value,
        user_id=str(decider),
        resource=RESOURCE,
        details={"approval_id": str(approval.id)},
    )
    if attempt is None:
        raise RuntimeError("the audit row could not be written; no token was changed")
    done: dict[str, list[str]] = {"rekeyed": [], "unchanged": [], "busy": []}
    try:
        await _rekey_all(done)
    except Exception as exc:
        await record_control_outcome(attempt, FAILED, type(exc).__name__, {"ids": done})
        raise
    left = len(done["busy"])
    await record_control_outcome(attempt, FAILED if left else SUCCESS, "partial" if left else None, {"ids": done})
    await add_system_comment(
        approval, session, f"{len(done['rekeyed'])} token(s) are now stored as a digest; {left} left as they were."
    )
    if left:
        raise RuntimeError(f"{left} MCP client token(s) were in use and keep their older form; propose again")


def register_mcp_token_rekey_action() -> None:
    """Idempotent. Server-only and admin-decided: this approves rewriting stored credentials."""
    register_post_approval_action(
        ACTION, execute_mcp_token_rekey, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )


__all__ = ["ACTION", "PROPOSED_BY", "RESOURCE", "execute_mcp_token_rekey", "register_mcp_token_rekey_action"]
