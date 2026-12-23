# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Move legacy ``system_secrets`` rows into the SLM vault, only after a human approved it (#22630, #17038).

ONE approved action covers N named keys, system keys and ``sso:provider:*`` keys alike (N = 1 is the
single-key case). Two steps, both through the backend's one approval queue (``slm_approval_client``):

1. ``propose_migration`` asks the queue to propose the move. The proposal carries the key NAMES in its
   ``keys`` payload (``node_id`` is their digest) and never a value.
2. After a human approved it, an SLM admin runs ``apply_migration``: the backend verifies the approval is a
   human's, for exactly this key set, and unused, and spends it; only then are the values copied, inside the
   SLM, into its own vault, one audit entry per key. It adds only: a legacy row is never deleted or changed,
   and a key already in the vault is skipped, so a rerun copies nothing twice.

Nothing in the SLM copies a stored credential any other way, and the backend never receives a value.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.slm_credential_actions import MIGRATION_MAX_KEYS, PROPOSAL_PATH, SLM_SECRET_MIGRATE, batch_id
from services import slm_vault
from services.slm_approval_client import ApprovalRefused, claim_at_queue, post_to_queue, report
from services.system_secrets_vault import is_migratable, migrate_key_to_vault

logger = get_logger(__name__)


def _subject(keys: list[str]) -> dict[str, Any]:
    """What a proposal and a claim name: the batch id and the key names, never a value."""
    return {"node_id": batch_id(keys), "keys": keys}


def _checked_keys(keys: list[str]) -> list[str]:
    """The sorted, de-duplicated key names; refuses an empty, oversized or ineligible set."""
    unique = sorted(set(keys))
    if not unique or len(unique) > MIGRATION_MAX_KEYS:
        raise ApprovalRefused(422, f"a migration names between 1 and {MIGRATION_MAX_KEYS} keys")
    if not all(is_migratable(key) for key in unique):
        raise ApprovalRefused(422, "a key in this set may never be migrated (the auth-bootstrap key)")
    try:
        for key in unique:
            slm_vault.refuse_reserved_vault_name(key)
    except slm_vault.SlmVaultReservedName:
        raise ApprovalRefused(422, "a key in this set uses a name the vault reserves") from None
    return unique


async def propose_migration(keys: list[str]) -> dict[str, Any]:
    """Ask the approval queue to propose moving *keys*; returns ``approval_id``, ``status`` and ``created``."""
    unique = _checked_keys(keys)
    response = await post_to_queue(PROPOSAL_PATH, {"action": SLM_SECRET_MIGRATE.name, **_subject(unique)})
    if response.status_code == 422:
        raise ApprovalRefused(422, "a key name in this set cannot be proposed for migration")
    if response.status_code not in (200, 201):
        raise ApprovalRefused(503, f"the approval queue answered HTTP {response.status_code}")
    return response.json()


async def _copy_all(db: AsyncSession, keys: list[str], actor: str) -> tuple[list[str], list[str]]:
    """Copy each key's legacy row into the vault (one audit entry per key); returns (copied, skipped)."""
    copied, skipped = [], []
    for key in keys:
        (copied if await migrate_key_to_vault(db, key, actor=actor) else skipped).append(key)
    return copied, skipped


async def _apply_claimed(
    db: AsyncSession, keys: list[str], approval_id: uuid.UUID, actor: str, subject: dict[str, str]
) -> tuple[list[str], list[str]]:
    """Copy and commit after the claim; any failure is reported ``apply_failed`` and surfaces as a refusal."""
    try:
        copied, skipped = await _copy_all(db, keys, actor)
        await db.commit()
    # set_secret flushes, so a same-key race can surface in the copy (SlmVaultConflict) or the commit
    except (IntegrityError, slm_vault.SlmVaultConflict) as exc:
        await db.rollback()
        await report(SLM_SECRET_MIGRATE.name, approval_id, subject, False, "conflict")
        raise ApprovalRefused(409, "a key in this set was added to the vault by another run") from exc
    except Exception as exc:
        await db.rollback()
        await report(SLM_SECRET_MIGRATE.name, approval_id, subject, False, type(exc).__name__)
        raise ApprovalRefused(500, "the copy failed after the approval was spent; propose it again") from exc
    return copied, skipped


async def apply_migration(
    db: AsyncSession, keys: list[str], approval_id: uuid.UUID, actor: str
) -> dict[str, list[str]]:
    """Claim *approval_id*, then copy *keys* into the SLM vault and commit; returns ``copied`` and ``skipped``.

    Raises ``ApprovalRefused``. Keys already in the vault are skipped; when every key is, nothing is claimed.
    "applied" is reported only after the commit succeeded. A failure after the claim is reported as
    ``apply_failed`` and needs a new approval: a spent approval is never reused.
    """
    if not slm_vault.root_key_usable():
        raise ApprovalRefused(503, "the SLM vault is not configured")
    unique = _checked_keys(keys)
    pending = [key for key in unique if not await slm_vault.has_secret(db, key)]
    if not pending:
        return {"copied": [], "skipped": unique}
    await claim_at_queue(SLM_SECRET_MIGRATE.name, approval_id, _subject(unique))
    subject = {"node_id": batch_id(unique)}  # the outcome names the approved batch, not just what was pending
    copied, _ = await _apply_claimed(db, pending, approval_id, actor, subject)
    skipped = sorted(set(unique) - set(copied))  # every approved key not copied now, whether skipped before or during
    await report(SLM_SECRET_MIGRATE.name, approval_id, subject, True, f"copied {len(copied)}, skipped {len(skipped)}")
    return {"copied": copied, "skipped": skipped}
