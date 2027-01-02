# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Skill Governance Engine (Phase 6)

Enforces FULL_AUTO / SEMI_AUTO / LOCKED modes for skill activation.
A request that needs a person is a row of the approval record (``skills/approval_rows.py``).
"""

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger
from skills.models import GovernanceMode, SkillActivationLevel, SkillPackage

if TYPE_CHECKING:
    pass  # future typing-only imports

logger = get_logger(__name__)


@dataclass
class ActivationResult:
    """Result of a governance activation request."""

    approved: bool
    requires_human_review: bool
    approval_id: str | None = None
    reason: str = ""
    trust_level: SkillActivationLevel = SkillActivationLevel.MONITORED


class GovernanceEngine:
    """Enforces skill activation governance policy."""

    def __init__(
        self,
        mode: GovernanceMode = GovernanceMode.SEMI_AUTO,
        default_trust: SkillActivationLevel = SkillActivationLevel.MONITORED,
    ) -> None:
        """Initialize with governance mode and default trust level."""
        self.mode = mode
        self.default_trust = default_trust

    async def request_activation(
        self,
        skill_name: str,
        requested_by: str,
        reason: str,
        skill_id: str | None = None,
    ) -> ActivationResult:
        """Process a skill activation request under the current governance mode."""
        if self.mode == GovernanceMode.LOCKED:
            return _locked_result()
        if self.mode == GovernanceMode.FULL_AUTO:
            return ActivationResult(
                approved=True,
                requires_human_review=False,
                reason="full_auto mode",
                trust_level=self.default_trust,
            )
        return await self._create_pending_approval(skill_name, requested_by, reason, skill_id=skill_id)

    async def approve(
        self,
        approval_id: str,
        admin_id: str,
        trust_level: SkillActivationLevel = SkillActivationLevel.MONITORED,
        notes: str = "",
    ) -> ActivationResult:
        """Admin approves a pending skill activation."""
        logger.info("Skill approved by %s: approval=%s", admin_id, approval_id)
        return ActivationResult(
            approved=True,
            requires_human_review=False,
            approval_id=approval_id,
            reason=f"approved by {admin_id}",
            trust_level=trust_level,
        )

    async def _create_pending_approval(
        self,
        skill_name: str,
        requested_by: str,
        reason: str,
        skill_id: str | None = None,
    ) -> ActivationResult:
        """File the pending request in the approval record (SEMI_AUTO mode)."""
        approval_id = str(uuid.uuid4())
        resolved_skill_id = skill_id or skill_name
        await _persist_approval(approval_id, resolved_skill_id, requested_by, reason, skill_name=skill_name)
        return ActivationResult(
            approved=False,
            requires_human_review=True,
            approval_id=approval_id,
            reason="pending admin approval",
        )


async def _persist_approval(
    approval_id: str, skill_id: str, requested_by: str, reason: str, *, skill_name: str | None = None
) -> None:
    """Write the row of the approval record; a failed write raises, so no caller gets an id without a row (#8734)."""
    from skills.approval_rows import file_skill_approval

    await file_skill_approval(approval_id, skill_id, requested_by, reason, skill_name=skill_name)


def _locked_result() -> ActivationResult:
    """Return a blocked ActivationResult for LOCKED governance mode."""
    return ActivationResult(
        approved=False,
        requires_human_review=False,
        reason="system is in locked mode — only admin can activate skills",
    )


def block_auto_promotion_of_imported(skill: SkillPackage) -> bool:
    """Return True if the skill was externally imported and must not be auto-promoted.

    Externally imported skills are always SANDBOXED and require explicit admin
    approval before they can be promoted to BUILTIN or TRUSTED.  This guard
    prevents a compromised catalog from silently elevating a skill's trust.

    Args:
        skill: The SkillPackage row to inspect.

    Returns:
        True when the skill carries the ``external_import`` manifest flag and
        should therefore be blocked from automatic promotion.
    """
    from skills.external_importer import is_externally_imported

    if is_externally_imported(skill):
        logger.info(
            "Auto-promotion blocked for externally imported skill '%s' (trust_level=%s)",
            skill.name,
            skill.trust_level,
        )
        return True
    return False
