# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC ReviewGatePolicyService — per-company, per-item-type human review gates (GH#8234).

Default policy: bug → requires_human_review=True, all others → False.
Call seed_defaults(session, company_id) on company creation to install these.
"""

import logging
import uuid
from typing import Optional, Sequence

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.enums import ActivityEventType, WorkItemType
from ..models.review_gate import LLCReviewGatePolicy
from .actor import audit, resolve_actor
from .authz import GRANTING_ROLES, membership_role
from .base import LLCServiceBase

logger = logging.getLogger(__name__)

_DEFAULT_POLICIES: dict[WorkItemType, bool] = {
    WorkItemType.BUG: True,
}

# #12618: cross-vendor second-opinion verifier tier — seeded OFF for every item
# type (design: docs/design/2026-07-26-cross-vendor-review-gate.md). Companies
# opt in explicitly per item type via update_policy(); the global
# AUTOBOT_LLC_CROSS_VENDOR_REVIEW_ENABLED switch must also be on for it to run.
_DEFAULT_CROSS_VENDOR_POLICIES: dict[WorkItemType, bool] = {}


class ReviewGatePolicyNotFoundError(Exception):
    """Raised when the requested policy does not exist."""


class ReviewGatePolicyConflictError(Exception):
    """Raised when a policy already exists for (company_id, item_type)."""


def _new_policy(
    company_id: str,
    item_type: WorkItemType,
    requires_human_review: bool,
    reviewer_role: Optional[str],
    requires_cross_vendor_review: bool,
) -> LLCReviewGatePolicy:
    """Build an unsaved policy row."""
    return LLCReviewGatePolicy(
        id=uuid.uuid4(),
        company_id=uuid.UUID(company_id),
        item_type=item_type,
        requires_human_review=requires_human_review,
        reviewer_role=reviewer_role,
        requires_cross_vendor_review=requires_cross_vendor_review,
    )


class ReviewGatePolicyService(LLCServiceBase):
    """CRUD + query service for llc_review_gate_policies."""

    async def _audit(
        self,
        session: AsyncSession,
        policy: LLCReviewGatePolicy,
        event: ActivityEventType,
        actor_user_id: Optional[str],
        actor_agent_id: Optional[str],
        after: dict,
    ) -> None:
        """Audit a policy change in the caller's transaction (#20101)."""
        actor = resolve_actor(actor_agent_id, actor_user_id)
        await audit(
            self.activity_log,
            session,
            company_id=str(policy.company_id),
            actor_type=actor.type,
            actor_id=actor.id,
            event_type=event,
            entity_type="llc_review_gate_policy",
            entity_id=str(policy.id),
            after={"item_type": policy.item_type.value, **after},
            metadata=actor.metadata(),
        )

    async def _audit_created(
        self,
        session: AsyncSession,
        policy: LLCReviewGatePolicy,
        actor_user_id: Optional[str],
        actor_agent_id: Optional[str],
        *,
        seeded: bool = False,
    ) -> None:
        """Audit a created policy: a seeded default records ``seeded``, an explicit one its reviewer role."""
        after: dict = {"requires_human_review": policy.requires_human_review}
        after.update({"seeded": True} if seeded else {"reviewer_role": policy.reviewer_role})
        event = ActivityEventType.REVIEW_GATE_POLICY_CREATED
        await self._audit(session, policy, event, actor_user_id, actor_agent_id, after)

    async def create_policy(
        self,
        session: AsyncSession,
        company_id: str,
        item_type: WorkItemType,
        *,
        requires_human_review: bool = False,
        reviewer_role: Optional[str] = None,
        requires_cross_vendor_review: bool = False,
        actor_user_id: Optional[str] = None,
        actor_agent_id: Optional[str] = None,
    ) -> LLCReviewGatePolicy:
        """Create a review gate policy. Raises ReviewGatePolicyConflictError on duplicate."""
        policy = _new_policy(company_id, item_type, requires_human_review, reviewer_role, requires_cross_vendor_review)
        session.add(policy)
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            raise ReviewGatePolicyConflictError(
                f"Policy already exists for company {company_id} / item_type {item_type.value}"
            )
        await self._audit_created(session, policy, actor_user_id, actor_agent_id)
        return policy

    async def get_policy(
        self,
        session: AsyncSession,
        company_id: str,
        item_type: WorkItemType,
    ) -> Optional[LLCReviewGatePolicy]:
        """Return the policy for (company_id, item_type) or None."""
        result = await session.execute(
            select(LLCReviewGatePolicy).where(
                LLCReviewGatePolicy.company_id == uuid.UUID(company_id),
                LLCReviewGatePolicy.item_type == item_type,
            )
        )
        return result.scalar_one_or_none()

    async def get_policy_by_id(
        self,
        session: AsyncSession,
        policy_id: str,
    ) -> Optional[LLCReviewGatePolicy]:
        result = await session.execute(
            select(LLCReviewGatePolicy).where(LLCReviewGatePolicy.id == uuid.UUID(policy_id))
        )
        return result.scalar_one_or_none()

    async def list_policies(
        self,
        session: AsyncSession,
        company_id: str,
    ) -> Sequence[LLCReviewGatePolicy]:
        result = await session.execute(
            select(LLCReviewGatePolicy)
            .where(LLCReviewGatePolicy.company_id == uuid.UUID(company_id))
            .order_by(LLCReviewGatePolicy.item_type)
        )
        return result.scalars().all()

    async def update_policy(
        self,
        session: AsyncSession,
        policy_id: str,
        *,
        requires_human_review: Optional[bool] = None,
        reviewer_role: Optional[str] = None,
        requires_cross_vendor_review: Optional[bool] = None,
        actor_user_id: Optional[str] = None,
        actor_agent_id: Optional[str] = None,
    ) -> LLCReviewGatePolicy:
        """Update mutable fields. Raises ReviewGatePolicyNotFoundError if missing."""
        policy = await self.get_policy_by_id(session, policy_id)
        if policy is None:
            raise ReviewGatePolicyNotFoundError(f"Policy {policy_id} not found")
        if requires_human_review is not None:
            policy.requires_human_review = requires_human_review
        if reviewer_role is not None:
            policy.reviewer_role = reviewer_role
        if requires_cross_vendor_review is not None:
            policy.requires_cross_vendor_review = requires_cross_vendor_review
        await session.flush()
        after = {
            "requires_human_review": policy.requires_human_review,
            "reviewer_role": policy.reviewer_role,
            "requires_cross_vendor_review": policy.requires_cross_vendor_review,
        }
        event = ActivityEventType.REVIEW_GATE_POLICY_UPDATED
        await self._audit(session, policy, event, actor_user_id, actor_agent_id, after)
        return policy

    async def delete_policy(
        self,
        session: AsyncSession,
        policy_id: str,
        *,
        actor_user_id: Optional[str] = None,
        actor_agent_id: Optional[str] = None,
    ) -> bool:
        """Delete a policy. Returns True if deleted, False if not found."""
        policy = await self.get_policy_by_id(session, policy_id)
        result = await session.execute(
            delete(LLCReviewGatePolicy)
            .where(LLCReviewGatePolicy.id == uuid.UUID(policy_id))
            .returning(LLCReviewGatePolicy.id)
        )
        deleted = result.scalar_one_or_none()
        await session.flush()
        if deleted is not None and policy is not None:
            event = ActivityEventType.REVIEW_GATE_POLICY_DELETED
            await self._audit(session, policy, event, actor_user_id, actor_agent_id, {})
        return deleted is not None

    async def seed_defaults(
        self,
        session: AsyncSession,
        company_id: str,
        *,
        actor_user_id: Optional[str] = None,
        actor_agent_id: Optional[str] = None,
    ) -> list[LLCReviewGatePolicy]:
        """Install default review gate policies for a new company.

        bug → requires_human_review=True
        All other work item types → requires_human_review=False

        Skips types that already have a policy (idempotent).
        """
        created = []
        for item_type in WorkItemType:
            existing = await self.get_policy(session, company_id, item_type)
            if existing is not None:
                continue
            requires = _DEFAULT_POLICIES.get(item_type, False)
            requires_cv = _DEFAULT_CROSS_VENDOR_POLICIES.get(item_type, False)
            policy = _new_policy(company_id, item_type, requires, None, requires_cv)
            session.add(policy)
            created.append(policy)
        if created:
            await session.flush()
        for policy in created:
            await self._audit_created(session, policy, actor_user_id, actor_agent_id, seeded=True)
        return created

    async def requires_review(
        self,
        session: AsyncSession,
        company_id: str,
        item_type: WorkItemType,
    ) -> tuple[bool, Optional[str]]:
        """Return (requires_human_review, reviewer_role) for this type, defaulting to False."""
        policy = await self.get_policy(session, company_id, item_type)
        if policy is None:
            return False, None
        return policy.requires_human_review, policy.reviewer_role

    async def missing_reviewer_role(
        self,
        session: AsyncSession,
        company_id: str,
        item_type: WorkItemType,
        reviewer_user_id: str,
    ) -> Optional[str]:
        """The role the policy demands of a reviewer that *reviewer_user_id* does not hold, else ``None`` (#21588).

        Only a policy that requires human review and names a ``reviewer_role`` constrains the reviewer; with no
        role the answer is ``None`` and the handoff is unchanged. The role is a company ``MembershipRole`` value
        and is matched exactly, except that an owner or admin (``GRANTING_ROLES``) always qualifies (owner ruling,
        #21588); no other role outranks another.
        """
        policy = await self.get_policy(session, company_id, item_type)
        if policy is None or not policy.requires_human_review or not policy.reviewer_role:
            return None
        held = await membership_role(session, uuid.UUID(company_id), uuid.UUID(reviewer_user_id), for_update=False)
        qualifies = held == policy.reviewer_role or held in GRANTING_ROLES
        return None if qualifies else policy.reviewer_role

    async def requires_cross_vendor_review(
        self,
        session: AsyncSession,
        company_id: str,
        item_type: WorkItemType,
    ) -> bool:
        """Return the cross-vendor policy flag for this item type, defaulting to False (#12618).

        Company-level opt-in only; callers must ALSO check
        ``config.cross_vendor_review_enabled`` before spending on a second
        provider call — this method never reads that global switch.
        """
        policy = await self.get_policy(session, company_id, item_type)
        if policy is None:
            return False
        return policy.requires_cross_vendor_review
