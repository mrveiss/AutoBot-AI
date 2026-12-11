# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Moves provider keys found in the environment into the System vault, only behind an approved request (#22614 AC4).

A key held only in the environment is read through the migration fallback of ``resolve_provider_key``. Nothing
moves it by itself (#17038): an admin PROPOSES the migration (``api/admin_provider_key_migration.py``) and, once a
human approves it, :func:`execute_provider_key_migration` stores each named key through the existing provider-key
store path (``capture_provider_key``). The environment value is never deleted or rewritten by code: the operator
removes it from the environment file afterwards, and the outcome says so. A name the vault already holds is
skipped, so a migration never overwrites a vaulted (possibly rotated) value. The outcome names keys and counts,
never a value.
"""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from services.approval_execution import register_post_approval_action
from services.kb_cleanup_proposals import record_cleanup_outcome, require_context
from services.provider_key_vault import VAULT_RESOLVED_CREDENTIAL_NAMES, _find_system_secret_id, capture_provider_key

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from models.approval import Approval

logger = get_logger(__name__)

#: The ``context["action"]`` value a proposal names to route here.
ACTION = "provider_key_env_migration"
#: The production module that PROPOSES this action (#17315).
PROPOSED_BY = "api.admin_provider_key_migration"
RESOURCE = "provider keys in the environment"
NAMES_KEY = "names"
_NEXT_STEP = (
    "The environment values were NOT removed or changed: remove them from the environment file, "
    "then restart the services"
)


def env_key_names() -> list[str]:
    """Provider-key names that have a value in the process environment (names only, never values)."""
    return sorted(name for name in VAULT_RESOLVED_CREDENTIAL_NAMES if os.environ.get(name))


async def migratable_names(session: "AsyncSession") -> list[str]:
    """The env-held names the vault does not already hold: what a migration would move."""
    return [name for name in env_key_names() if await _find_system_secret_id(session, name) is None]


def _actor_uuid(approval: "Approval") -> uuid.UUID | None:
    """The deciding admin's id (else the proposer's) as the vault's ``created_by``; None when neither is a UUID."""
    for candidate in (approval.decided_by_user, getattr(approval, "requested_by_agent", None)):
        try:
            return uuid.UUID(str(candidate))
        except ValueError:
            continue
    return None


async def _migrate_one(session: "AsyncSession", name: str, actor: uuid.UUID) -> str:
    """Store one env key in the vault; returns ``migrated``, ``skipped`` or ``failed`` (never a value)."""
    value = os.environ.get(name, "")
    if not value or name not in VAULT_RESOLVED_CREDENTIAL_NAMES:
        return "skipped"
    try:
        if await _find_system_secret_id(session, name) is not None:
            return "skipped"  # the vault wins: never overwrite what it holds
        await capture_provider_key(session, name=name, plaintext=value, created_by=actor)
        await session.commit()
    except Exception as exc:  # noqa: BLE001 -- one key's failure is that key's outcome, never the batch's
        logger.error("provider-key migration of one key failed: %s", type(exc).__name__)
        await session.rollback()
        return "failed"
    return "migrated"


async def _migrate_all(session: "AsyncSession", names: list[str], actor: uuid.UUID) -> dict[str, list[str]]:
    outcome: dict[str, list[str]] = {"migrated": [], "skipped": [], "failed": []}
    for name in names:
        outcome[await _migrate_one(session, name, actor)].append(name)
    return outcome


def _describe(outcome: dict[str, list[str]]) -> str:
    parts = [f"{label}: {', '.join(found)}" for label, found in outcome.items() if found]
    return "; ".join([*parts, _NEXT_STEP])


async def execute_provider_key_migration(approval: "Approval", session: "AsyncSession") -> None:
    """Move every named env key into the vault once approved, and record what happened."""
    (names,) = require_context(approval, NAMES_KEY)
    actor = _actor_uuid(approval)
    if actor is None:
        await _record(approval, session, False, "the approver has no user id to attribute the vault write to")
        return
    outcome = await _migrate_all(session, [n for n in names if n in VAULT_RESOLVED_CREDENTIAL_NAMES], actor)
    await _record(approval, session, not outcome["failed"], _describe(outcome))


async def _record(approval: "Approval", session: "AsyncSession", done: bool, reason: str) -> None:
    await record_cleanup_outcome(
        approval,
        session,
        operation="provider_key.env_migration",
        done=done,
        resource=RESOURCE,
        summary="Provider-key migration",
        reason=reason,
    )


def register_provider_key_migration() -> None:
    """Idempotent. Server-only and admin-decided: this approves writing credentials into the vault."""
    register_post_approval_action(
        ACTION, execute_provider_key_migration, proposed_by=PROPOSED_BY, server_only=True, admin_only=True
    )


__all__ = ["ACTION", "PROPOSED_BY", "execute_provider_key_migration", "register_provider_key_migration"]
