# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Config Revision Service (#1404)

Manages configuration audit trail: recording changes with before/after
snapshots, computing diffs, redacting secrets, and rolling back to any
prior revision.


Which keys are secrets is decided by the canonical
``autobot_shared.secret_redaction`` (``MatchPolicy.BROAD`` -- stored snapshots
favour recall); this module declares no vocabulary (#17337). See
``docs/developer/REDACTION_BOUNDARY.md``.
"""

import asyncio
import uuid
from typing import Any, Dict, List

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER, MatchPolicy, is_credential_entry, redact_nested
from models.config_revision import ConfigRevision
from services.config_rollback import rollback_locked

logger = get_logger(__name__)

_REDACTED = REDACTED_PLACEHOLDER  # the one value placeholder (#19337)


def _is_secret_key(key: str, value: Any) -> bool:
    """Return True if the value under *key* must be masked (#1404, value-aware #17336)."""
    return is_credential_entry(key, value, MatchPolicy.BROAD)


def redact_secrets(config_dict: Dict[str, Any] | None) -> Dict[str, Any] | None:
    """Return a copy of config_dict with secret values masked at every depth (#1404, #23909).

    A top-level key is judged as before, counts included (#17336); everything
    below it goes to the canonical recursive redactor.
    """
    if config_dict is None:
        return None
    return {k: (_REDACTED if _is_secret_key(k, v) else redact_nested(v, name=str(k))) for k, v in config_dict.items()}


def compute_flat_diff(before: Dict[str, Any], after: Dict[str, Any], prefix: str = "") -> Dict[str, Any]:
    """Return a flat dict of keys whose values changed between *before* and *after*.

    Only leaf values are compared; nested dicts are recursed into.
    """
    diff: Dict[str, Any] = {}
    for key in set(before) | set(after):
        full_key = f"{prefix}.{key}" if prefix else key
        bval = before.get(key)
        aval = after.get(key)
        if isinstance(bval, dict) and isinstance(aval, dict):
            diff.update(compute_flat_diff(bval, aval, prefix=full_key))
        elif bval != aval:
            diff[full_key] = {"before": bval, "after": aval}
    return diff


def compute_shown_diff(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """:func:`compute_flat_diff` for a response: every changed key, its values masked as a read masks them.

    A key whose two sides look the same once masked is a changed credential, so both sides are the mask (#23716).
    """
    shown = compute_flat_diff(redact_secrets(before) or {}, redact_secrets(after) or {})
    return {key: shown.get(key, {"before": _REDACTED, "after": _REDACTED}) for key in compute_flat_diff(before, after)}


def compute_diff(
    before: Dict[str, Any] | None,
    after: Dict[str, Any],
) -> List[str]:
    """Return sorted list of top-level keys that differ between snapshots (#1404).

    Snapshots arrive masked, so a change to a credential alone lists no key.
    """
    before = before or {}
    all_keys = set(before) | set(after)
    return sorted(k for k in all_keys if before.get(k) != after.get(k))


class ConfigRevisionService:
    """Service for config revision CRUD and rollback (#1404)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # -- Write ---------------------------------------------------------

    async def create_revision(
        self,
        entity_type: str,
        entity_id: str,
        before_config: Dict[str, Any] | None,
        after_config: Dict[str, Any],
        source: str,
        created_by: str,
    ) -> ConfigRevision:
        """Persist a new config revision with redacted snapshots (#1404)."""
        safe_before = redact_secrets(before_config)
        safe_after = redact_secrets(after_config)
        changed = compute_diff(safe_before, safe_after)

        revision = ConfigRevision(
            entity_type=entity_type,
            entity_id=entity_id,
            before_config=safe_before,
            after_config=safe_after,
            changed_keys=changed,
            source=source,
            created_by=created_by,
        )
        self.session.add(revision)
        await self.session.commit()
        await self.session.refresh(revision)

        logger.info(
            "Config revision %s created: %s/%s by %s (%s keys changed)",
            revision.id,
            entity_type,
            entity_id,
            created_by,
            len(changed),
        )
        return revision

    async def rollback_to_revision(
        self,
        revision_id: uuid.UUID,
        created_by: str,
    ) -> ConfigRevision:
        """Restore config to a prior snapshot and record the rollback (#1404).

        The snapshot is applied to the live config first (#18478); a failed
        apply raises before any rollback row is written. Returns the new
        revision that captures the rollback action.
        """
        target = await self._get_or_raise(revision_id)
        live_before, live_after = await asyncio.to_thread(
            rollback_locked,
            target.entity_type,
            target.entity_id,
            target.after_config or {},
            target.before_config,
        )
        new_revision = await self._record_applied_rollback(target, revision_id, created_by, live_before, live_after)
        logger.info(
            "Rolled back %s/%s to revision %s (new revision %s)",
            target.entity_type,
            target.entity_id,
            revision_id,
            new_revision.id,
        )
        return new_revision

    async def _record_applied_rollback(self, target, revision_id, created_by, live_before, live_after):
        """Record a rollback whose snapshot is already live; a failed write is logged, then raised."""
        try:
            return await self.create_revision(
                entity_type=target.entity_type,
                entity_id=target.entity_id,
                before_config=live_before,
                after_config=live_after,
                source="rollback",
                created_by=created_by,
            )
        except Exception:
            logger.error(
                "Rollback of %s/%s to revision %s was applied live but its audit row was not written",
                target.entity_type,
                target.entity_id,
                revision_id,
                exc_info=True,
            )
            raise

    # -- Read ----------------------------------------------------------

    async def get_revisions(
        self,
        entity_type: str,
        entity_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> List[ConfigRevision]:
        """List revisions for an entity, newest first (#1404)."""
        stmt = (
            select(ConfigRevision)
            .where(
                ConfigRevision.entity_type == entity_type,
                ConfigRevision.entity_id == entity_id,
            )
            .order_by(ConfigRevision.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_revision(self, revision_id: uuid.UUID) -> ConfigRevision | None:
        """Fetch a single revision by primary key (#1404)."""
        stmt = select(ConfigRevision).where(ConfigRevision.id == revision_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    # -- Internal helpers ----------------------------------------------

    async def _get_or_raise(self, revision_id: uuid.UUID) -> ConfigRevision:
        """Load revision or raise ValueError if not found (#1404)."""
        revision = await self.get_revision(revision_id)
        if revision is None:
            raise ValueError(f"ConfigRevision {revision_id} not found")
        return revision

    async def _get_latest(
        self,
        entity_type: str,
        entity_id: str,
    ) -> ConfigRevision | None:
        """Return the most recent revision for an entity (#1404)."""
        stmt = (
            select(ConfigRevision)
            .where(
                ConfigRevision.entity_type == entity_type,
                ConfigRevision.entity_id == entity_id,
            )
            .order_by(ConfigRevision.created_at.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
