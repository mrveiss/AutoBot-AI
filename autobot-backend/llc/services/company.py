# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""CompanyService — LLC lifecycle management for Organization entities (GH#8211).

Extends LLCServiceBase with CRUD operations, sub-company tree traversal,
ancestry lookup, budget enforcement, and status lifecycle transitions
(suspend / archive).
"""

import uuid
from typing import List, Optional

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import now_utc
from autobot_shared.user_management.organization_service import OrganizationDeletionRefusedError
from llc.models.company import CompanyCreate, CompanyTreeNode, CompanyUpdate
from llc.models.contact import LLCContact
from llc.models.enums import LLCCompanyStatus
from user_management.models.organization import Organization

from .authz import NotAuthorisedError, may_attach_under, require_company_admin, require_company_admin_unless_platform
from .base import LLCServiceBase
from .company_audit import audit_company_created
from .company_ceo import CompanyCEOService
from .company_move_lock import CompanyCycleError, CompanyMoveLockMixin, deadlock_is_contention
from .company_os.errors import CompanyOsError
from .tree_walk import walk_down, walk_up

logger = get_logger(__name__)


class CompanyNotFoundError(Exception):
    """Raised when the requested company does not exist."""


class CompanyMoveForbiddenError(NotAuthorisedError):
    """A move refused for lack of the deciding role (#19634).

    Its text is fixed and safe to show; the ids and roles behind it are logged, never
    returned. ``public_detail`` is what the route puts in the 403.
    """

    @property
    def public_detail(self) -> str:
        return str(self)


#: The fixed 403 texts, keyed by "is the deciding org the moved org itself".
_MOVE_DETAIL = {
    True: "Only an owner/admin of this company may attach it under a parent",
    False: "Moving this company out of its parent must be done by an owner/admin of the parent org",
}


class CompanyBudgetError(Exception):
    """Raised when a child company budget would exceed parent remaining budget."""


class CompanyIssuePrefixConflictError(Exception):
    """Raised when the requested issue_prefix is already taken."""


class CompanyHasChildrenError(OrganizationDeletionRefusedError):
    """Raised when attempting to delete a company that still has child companies, also ones that are off."""

    public_detail = "This organization still has child companies. Move or delete them first."


class CompanyService(CompanyMoveLockMixin, LLCServiceBase):
    """LLC service for company CRUD + lifecycle operations.

    All methods accept an ``AsyncSession`` so they can participate in the
    caller's transaction.  Callers are responsible for ``session.commit()``.
    """

    def __init__(self, session: AsyncSession, **kwargs) -> None:
        super().__init__(**kwargs)
        self.session = session

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    async def create(self, data: CompanyCreate, *, actor_user_id: Optional[str] = None) -> Organization:
        """Create a company (an Organization); writes ``company.created`` for ``actor_user_id`` (#20101)."""
        await self._assert_prefix_unique(data.issue_prefix)

        if data.parent_org_id is not None:
            parent = await self._get_or_404(data.parent_org_id, for_update=True)  # not one being deleted (#24103)
            await self._assert_budget_fits(parent, data.budget_monthly_cents)

        org = Organization(
            name=data.name,
            slug=data.slug,
            description=data.description,
            settings={},
            parent_org_id=data.parent_org_id,
            issue_prefix=data.issue_prefix,
            budget_monthly_cents=data.budget_monthly_cents,
            brand_color=data.brand_color,
            require_approval_for_hires=data.require_approval_for_hires,
            require_approval_for_budget_raises=data.require_approval_for_budget_raises,
            llc_status=data.llc_status.value,
        )
        self.session.add(org)
        await self.session.flush()

        await self._place_in_hierarchy(org, actor_user_id)
        await audit_company_created(self.activity_log, self.session, org, actor_user_id)

        logger.info("LLC company created: %s (id=%s)", org.name, org.id)
        return org

    async def _place_in_hierarchy(self, org: Organization, actor_user_id: Optional[str] = None) -> None:
        """Cycle-check a sub-organization; give a company -- and only a company -- its CEO.

        #15770: a company with no CEO is a disconnected forest, so it is provisioned
        here rather than lazily on first read. #15907: a sub-organization gets none
        (migration 20260907_090, #15892). A soft-deleted org never reaches this:
        ``deleted_at`` is unset on a row this transaction has just inserted.
        """
        if org.parent_org_id is not None:
            await self._assert_no_cycle(org.id, org.parent_org_id)
        await CompanyCEOService().sync_with_parent(self.session, org.id, org.parent_org_id, actor_user_id=actor_user_id)

    async def get(self, company_id: uuid.UUID) -> Organization:
        """Return the company or raise CompanyNotFoundError."""
        return await self._get_or_404(company_id)

    async def update(
        self,
        company_id: uuid.UUID,
        data: CompanyUpdate,
        *,
        actor_user_id: Optional[uuid.UUID] = None,
        platform_admin: bool = False,
    ) -> Organization:
        """Apply a partial update; a changed ``parent_org_id`` goes through :meth:`move`.

        ``parent_org_id`` alone distinguishes absent from null (#19589): an explicit
        ``null`` promotes to top level, an omitted field leaves the parent alone.
        Every other field keeps "``None`` means unchanged".
        """
        org = await self._apply_parent_change(await self._get_or_404(company_id), data, actor_user_id, platform_admin)
        await self._require_gate_admin(org, data, actor_user_id, platform_admin)
        await self._assert_fields_fit(org, data)
        for field, value in data.model_dump(exclude_none=True, exclude={"parent_org_id"}).items():
            setattr(org, field, value.value if isinstance(value, LLCCompanyStatus) else value)
        # #12322: ``updated_at`` comes back inline from the UPDATE's RETURNING
        # (``eager_defaults=True``), so the router's sync serialization is safe.
        await self.session.flush()
        logger.info("LLC company updated: %s (id=%s)", org.name, org.id)
        return org

    async def _apply_parent_change(
        self,
        org: Organization,
        data: CompanyUpdate,
        actor_user_id: Optional[uuid.UUID],
        platform_admin: bool,
    ) -> Organization:
        """Move first, so a caller without move rights gets 403 before any field check (#19634)."""
        if "parent_org_id" not in data.model_fields_set or data.parent_org_id == org.parent_org_id:
            return org
        return await self.move(org.id, data.parent_org_id, actor_user_id=actor_user_id, platform_admin=platform_admin)

    async def _require_gate_admin(
        self, org: Organization, data: CompanyUpdate, actor_user_id: Optional[uuid.UUID], platform_admin: bool
    ) -> None:
        """Changing a ``require_approval_for_*`` gate is the board's call, not any member's (#8214).

        A member who could switch the gate off could then hire without approval. A value equal to the
        current one changes nothing, so a form that re-sends it does not make a member's edit a 403.
        """
        changed = any(
            wanted is not None and wanted != getattr(org, field)
            for field, wanted in (
                ("require_approval_for_hires", data.require_approval_for_hires),
                ("require_approval_for_budget_raises", data.require_approval_for_budget_raises),
            )
        )
        if not changed:
            return
        await require_company_admin_unless_platform(self.session, org.id, actor_user_id, platform_admin=platform_admin)

    async def _assert_fields_fit(self, org: Organization, data: CompanyUpdate) -> None:
        """Prefix uniqueness, and the budget against the parent the org now has (after any move)."""
        if data.issue_prefix is not None and data.issue_prefix != org.issue_prefix:
            await self._assert_prefix_unique(data.issue_prefix)
        if data.budget_monthly_cents is not None and org.parent_org_id is not None:
            parent = await self._get_or_404(org.parent_org_id)
            await self._assert_budget_fits(parent, data.budget_monthly_cents, exclude_id=org.id)

    async def move(
        self,
        company_id: uuid.UUID,
        parent_org_id: Optional[uuid.UUID],
        *,
        actor_user_id: Optional[uuid.UUID],
        platform_admin: bool = False,
    ) -> Organization:
        """Re-parent *company_id* (``None`` = top level); the CEO follows the move (#15907).

        Authorized here so every caller inherits it (#19634): an org with a parent is
        moved by an owner/admin of that parent, a top-level org by its own owner/admin,
        and a new parent needs owner/admin there (else not found); a platform admin
        passes every check. The moved org and the new parent's ancestor chain are
        locked first (#19593), so the cycle check and the CEO sync read a tree no
        concurrent move can change before this transaction ends.
        """
        await self._authorize_move_target(company_id, parent_org_id, actor_user_id, platform_admin)
        await self._lock_move_rows(company_id, parent_org_id)
        # Everything from here on runs under the move's locks and can still lose a lock
        # race (the relock, the flush, the CEO sync's writes): a deadlock is a 409.
        async with deadlock_is_contention():
            # Already locked above; ``for_update`` is a no-op relock kept for its
            # ``populate_existing``, which replaces any pre-lock copy in the identity map.
            org = await self._get_or_404(company_id, for_update=True)
            await self._authorize_locked_move(org, parent_org_id, actor_user_id, platform_admin)
            await self._reparent(org, parent_org_id, actor_user_id)
        return org

    async def _reparent(
        self, org: Organization, parent_org_id: Optional[uuid.UUID], actor: Optional[uuid.UUID]
    ) -> None:
        """Set the parent; the CEO follows a move between top level and sub-organization, naming the mover."""
        if parent_org_id is not None:
            await self._get_or_404(parent_org_id)
            await self._assert_no_cycle(org.id, parent_org_id)
        was_company = org.parent_org_id is None
        org.parent_org_id = parent_org_id
        await self.session.flush()
        if (parent_org_id is None) != was_company:
            await CompanyCEOService().sync_with_parent(self.session, org.id, parent_org_id, actor_user_id=actor)

    async def _authorize_move_target(
        self,
        company_id: uuid.UUID,
        parent_org_id: Optional[uuid.UUID],
        actor_user_id: Optional[uuid.UUID],
        platform_admin: bool,
    ) -> None:
        """Before any lock, on an unlocked read: the move's authority, then the new parent.

        Checked first so a caller with no rights never takes a row lock.
        :meth:`_authorize_locked_move` repeats both under the lock.
        """
        if platform_admin:
            return
        org = await self._get_or_404(company_id)
        for target_id in self._move_check_order(org, parent_org_id):
            await self._require_move_role(org, target_id, parent_org_id, actor_user_id, for_update=False)

    async def _authorize_locked_move(
        self,
        org: Organization,
        parent_org_id: Optional[uuid.UUID],
        actor_user_id: Optional[uuid.UUID],
        platform_admin: bool,
    ) -> None:
        """Under the org locks: both checks again, each deciding membership row ``FOR UPDATE``.

        Lock order is the org rows by id (taken already), then memberships by
        ``(company_id, user_id)`` -- one actor, so by company id. A revoke of either
        deciding role then waits for this move, and a deadlock is a retryable 409.
        """
        if platform_admin:
            return
        async with deadlock_is_contention():
            for target_id in sorted(self._move_check_order(org, parent_org_id)):
                await self._require_move_role(org, target_id, parent_org_id, actor_user_id, for_update=True)

    @staticmethod
    def _move_check_order(org: Organization, parent_org_id: Optional[uuid.UUID]) -> List[uuid.UUID]:
        """The orgs whose role decides a move, authority first (maintainer ruling, 2026-10-26).

        The authority: an org with a parent is moved from that parent (promotion or
        sideways), needing no role in the sub-org; a top-level org decides itself.
        Then the new parent, if any. A platform admin skips both. "403 before 404"
        holds for the unlocked pre-check, which keeps this order. The under-lock check
        sorts it into lock order, so if a role changes in between, a caller can get
        404 where the pre-check would have said 403: still a refusal, never a pass.
        """
        leaving = org.parent_org_id is not None and org.parent_org_id != parent_org_id
        authority = org.parent_org_id if leaving else org.id
        return [authority] + ([parent_org_id] if parent_org_id is not None else [])

    async def _require_move_role(
        self,
        org: Organization,
        target_id: uuid.UUID,
        parent_org_id: Optional[uuid.UUID],
        actor_user_id: Optional[uuid.UUID],
        *,
        for_update: bool,
    ) -> None:
        """Owner/admin on *target_id*; refusals carry a fixed public text, the detail is logged.

        The new parent goes through :func:`may_attach_under`, #12233's rule shared with
        create, and refuses as not found so an unadministered parent reads as missing.
        """
        if target_id == parent_org_id:
            if not await may_attach_under(
                self.session, target_id, actor_user_id, platform_admin=False, for_update=for_update
            ):
                raise CompanyNotFoundError("Company not found")
            return
        try:
            await require_company_admin(self.session, target_id, actor_user_id, for_update=for_update)
        except NotAuthorisedError as exc:
            logger.info("Company move of %s refused at %s: %s", org.id, target_id, exc)
            raise CompanyMoveForbiddenError(_MOVE_DETAIL[target_id == org.id]) from exc

    async def list_root_companies(self, include_archived: bool = False) -> List[Organization]:
        """Return all top-level companies (parent_org_id IS NULL).

        ARCHIVED companies are hidden by default (#12212) so retired/abandoned
        entries do not clutter the selector; pass ``include_archived=True`` to
        surface them again (the "show archived" toggle) so they stay recoverable.
        """
        stmt = select(Organization).where(Organization.parent_org_id.is_(None)).where(Organization.deleted_at.is_(None))
        if not include_archived:
            stmt = stmt.where(Organization.llc_status != LLCCompanyStatus.ARCHIVED.value)
        result = await self.session.execute(stmt.order_by(Organization.name))
        return list(result.scalars().all())

    async def list_children(self, parent_id: uuid.UUID) -> List[Organization]:
        """Return direct children of the given company."""
        result = await self.session.execute(
            select(Organization)
            .where(Organization.parent_org_id == parent_id)
            .where(Organization.deleted_at.is_(None))
            .order_by(Organization.name)
        )
        return list(result.scalars().all())

    async def prepare_deletion(self, company_id: uuid.UUID, actor_user_id: Optional[str] = None) -> Organization:
        """Everything a deletion of the company needs besides the row itself, whichever route deletes it (#24103).

        Raises CompanyHasChildrenError when child companies exist, also ones that are off, preventing
        orphaned children that ON DELETE SET NULL cannot handle for soft-deletes.

        #13969 review M2: the company's contacts are pure PII with their own "deletion removes PII" criterion. No
        listing shows those of a soft-deleted company, so they must not sit at rest forever: they go in the same
        transaction. Reassigning them instead is a product decision (#13998).
        """
        org = await self._get_or_404(company_id, for_update=True)  # serialises with a heartbeat enable (#15907)
        children = await self.list_children(company_id)
        if children:
            raise CompanyHasChildrenError(
                f"Company {company_id} has {len(children)} child company(s); "
                "re-parent or delete children before deleting the parent"
            )
        await CompanyCEOService().stop_company_heartbeats(self.session, company_id, actor_user_id)
        await self.session.execute(sa_delete(LLCContact).where(LLCContact.company_id == company_id))
        return org

    async def delete(self, company_id: uuid.UUID, actor_user_id: Optional[str] = None) -> None:
        """Soft-delete a company; see :meth:`prepare_deletion` for what goes with it and what refuses it."""
        org = await self.prepare_deletion(company_id, actor_user_id)
        org.soft_delete()
        await self.session.flush()
        logger.info("LLC company soft-deleted: %s (id=%s), its contacts purged, heartbeats off", org.name, org.id)

    # ------------------------------------------------------------------
    # Status transitions
    # ------------------------------------------------------------------

    # Valid states from which activate() is allowed (ONBOARDING -> ACTIVE, or
    # PAUSED -> ACTIVE as a resume). Issue #12211: without this, a company can
    # never leave ONBOARDING.
    _ACTIVATE_FROM: frozenset[str] = frozenset({LLCCompanyStatus.ONBOARDING.value, LLCCompanyStatus.PAUSED.value})
    # Valid states from which suspend() is allowed
    _SUSPEND_FROM: frozenset[str] = frozenset({LLCCompanyStatus.ONBOARDING.value, LLCCompanyStatus.ACTIVE.value})
    # Valid states from which offboard() is allowed. Issue #12234: OFFBOARDING
    # was defined and included in _ARCHIVE_FROM (below) but nothing ever
    # transitioned a company into it, making the state unreachable.
    _OFFBOARD_FROM: frozenset[str] = frozenset({LLCCompanyStatus.ACTIVE.value})
    # Valid states from which archive() is allowed
    _ARCHIVE_FROM: frozenset[str] = frozenset({LLCCompanyStatus.PAUSED.value, LLCCompanyStatus.OFFBOARDING.value})

    async def _transition(
        self,
        company_id: uuid.UUID,
        *,
        verb: str,
        allowed_from: frozenset[str],
        target: LLCCompanyStatus,
        log_msg: str,
        **field_updates: object,
    ) -> Organization:
        """Shared status-transition primitive (#12238): guard + set + flush + log.

        Loads the company, rejects an out-of-range current ``llc_status`` with
        the canonical ``Cannot {verb} company in '<state>' state`` ValueError,
        applies ``llc_status=target`` plus any *field_updates* (in order), then
        flushes and logs *log_msg*. The public activate/suspend/offboard/archive
        methods are thin wrappers so guard + messages live in one place.
        """
        org = await self._get_or_404(company_id)
        if org.llc_status not in allowed_from:
            raise CompanyOsError(
                f"Cannot {verb} company in '{org.llc_status}' state "
                f"(allowed from: {', '.join(sorted(allowed_from))})"
            )
        org.llc_status = target.value
        for field, value in field_updates.items():
            setattr(org, field, value)
        await self.session.flush()
        # #12322: the onupdate `updated_at` is populated inline by the UPDATE's
        # RETURNING clause (Base sets ``eager_defaults=True``), so it is never
        # expired after flush() and the router's sync response serialization is
        # safe. The previous per-call ``session.refresh(org, ["updated_at"])``
        # (#12309) is now redundant and removed.
        logger.info(log_msg, org.name, org.id)
        return org

    async def activate(self, company_id: uuid.UUID) -> Organization:
        """Transition company to ACTIVE status.

        Allowed from ONBOARDING (finish onboarding) or PAUSED (resume) — raises
        ValueError otherwise. Clears any pause state so a resumed company is no
        longer marked paused (#12211).
        """
        return await self._transition(
            company_id,
            verb="activate",
            allowed_from=self._ACTIVATE_FROM,
            target=LLCCompanyStatus.ACTIVE,
            log_msg="LLC company activated: %s (id=%s)",
            pause_reason=None,
            paused_at=None,
        )

    async def suspend(self, company_id: uuid.UUID, reason: Optional[str] = None) -> Organization:
        """Transition company to PAUSED status.

        Only allowed from ONBOARDING or ACTIVE — raises ValueError otherwise.
        """
        return await self._transition(
            company_id,
            verb="suspend",
            allowed_from=self._SUSPEND_FROM,
            target=LLCCompanyStatus.PAUSED,
            log_msg="LLC company suspended: %s (id=%s)",
            pause_reason=reason,
            paused_at=now_utc(),
        )

    async def offboard(self, company_id: uuid.UUID) -> Organization:
        """Transition company to OFFBOARDING status.

        Only allowed from ACTIVE — raises ValueError otherwise. This is the
        step before archive() (#12234): OFFBOARDING was already a valid
        ``_ARCHIVE_FROM`` source but no transition ever set it, leaving it
        unreachable.
        """
        return await self._transition(
            company_id,
            verb="offboard",
            allowed_from=self._OFFBOARD_FROM,
            target=LLCCompanyStatus.OFFBOARDING,
            log_msg="LLC company offboarding started: %s (id=%s)",
        )

    async def archive(self, company_id: uuid.UUID) -> Organization:
        """Transition company to ARCHIVED status.

        Only allowed from PAUSED or OFFBOARDING — raises ValueError otherwise.
        """
        return await self._transition(
            company_id,
            verb="archive",
            allowed_from=self._ARCHIVE_FROM,
            target=LLCCompanyStatus.ARCHIVED,
            log_msg="LLC company archived: %s (id=%s)",
        )

    # ------------------------------------------------------------------
    # Tree / ancestry
    # ------------------------------------------------------------------

    async def get_sub_company_tree(self, org_id: uuid.UUID) -> CompanyTreeNode:
        """Return the recursive sub-company tree rooted at org_id."""
        root = await self._get_or_404(org_id)
        below = walk_down(Organization.id, Organization.parent_org_id, org_id)
        # Children of a deleted company are read too, but the tree never reaches them.
        parents = Organization.parent_org_id.in_(select(below.c.id))
        stmt = select(Organization).where(parents, Organization.deleted_at.is_(None)).order_by(Organization.name)
        children: dict[Optional[uuid.UUID], list[Organization]] = {}
        for child in (await self.session.execute(stmt)).scalars():
            children.setdefault(child.parent_org_id, []).append(child)
        return self._build_tree_node(root, children)

    async def get_ancestry(self, org_id: uuid.UUID) -> List[Organization]:
        """Return the chain of ancestors from root down to org_id (exclusive)."""
        above = walk_up(Organization.id, Organization.parent_org_id, org_id)
        stmt = select(Organization).where(Organization.id.in_(select(above.c.id)), Organization.deleted_at.is_(None))
        live = {row.id: row for row in (await self.session.execute(stmt)).scalars()}
        chain: List[Organization] = []
        current_id: Optional[uuid.UUID] = org_id
        while current_id is not None and current_id not in {c.id for c in chain}:
            company = live.get(current_id)
            if company is None:
                raise CompanyNotFoundError(f"Company {current_id} not found")
            chain.append(company)
            current_id = company.parent_org_id
        return chain[:0:-1]  # without org_id itself, root first

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _get_or_404(self, company_id: uuid.UUID, for_update: bool = False) -> Organization:
        stmt = select(Organization).where(Organization.id == company_id).where(Organization.deleted_at.is_(None))
        if for_update:
            # Re-read under the lock: a row already in the identity map would otherwise
            # keep the value read before the lock was granted.
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        result = await self.session.execute(stmt)
        org = result.scalar_one_or_none()
        if org is None:
            raise CompanyNotFoundError(f"Company {company_id} not found")
        return org

    async def get_live_for_update(self, company_id: uuid.UUID) -> Organization:
        """Lock and return a live company, or raise :class:`CompanyNotFoundError` (#15907)."""
        return await self._get_or_404(company_id, for_update=True)

    async def _assert_prefix_unique(self, prefix: Optional[str]) -> None:
        if prefix is None:
            return
        result = await self.session.execute(
            select(Organization.id).where(Organization.issue_prefix == prefix).where(Organization.deleted_at.is_(None))
        )
        if result.scalar_one_or_none() is not None:
            raise CompanyIssuePrefixConflictError(f"issue_prefix '{prefix}' is already taken")

    async def _assert_budget_fits(
        self,
        parent: Organization,
        child_budget_cents: int,
        exclude_id: Optional[uuid.UUID] = None,
    ) -> None:
        """Ensure child budget does not exceed parent remaining budget.

        Pass exclude_id=company_id when updating an existing child to avoid
        double-counting that child's current allocation.
        """
        if parent.budget_monthly_cents == 0:
            return
        existing_children_total = await self._sum_children_budget(parent.id, exclude_id=exclude_id)
        remaining = parent.budget_monthly_cents - parent.spent_monthly_cents - existing_children_total
        if child_budget_cents > remaining:
            raise CompanyBudgetError(
                f"Child budget {child_budget_cents} cents exceeds parent remaining " f"budget {remaining} cents"
            )

    async def _sum_children_budget(
        self,
        parent_id: uuid.UUID,
        exclude_id: Optional[uuid.UUID] = None,
    ) -> int:
        stmt = (
            select(Organization.budget_monthly_cents)
            .where(Organization.parent_org_id == parent_id)
            .where(Organization.deleted_at.is_(None))
        )
        if exclude_id is not None:
            stmt = stmt.where(Organization.id != exclude_id)
        result = await self.session.execute(stmt)
        return sum(row for row in result.scalars().all())

    def _build_tree_node(
        self,
        org: Organization,
        children: dict[Optional[uuid.UUID], list[Organization]],
        visited: frozenset[uuid.UUID] = frozenset(),
    ) -> CompanyTreeNode:
        if org.id in visited:
            raise CompanyCycleError(f"Cycle detected in company tree at id={org.id}")
        return CompanyTreeNode(
            id=org.id,
            name=org.name,
            slug=org.slug,
            llc_status=LLCCompanyStatus(org.llc_status),
            children=[self._build_tree_node(c, children, visited | {org.id}) for c in children.get(org.id, [])],
        )

    async def _assert_no_cycle(self, target_id: uuid.UUID, new_parent_id: uuid.UUID) -> None:
        """Raise CompanyCycleError if setting new_parent_id would create a cycle."""
        if target_id in await self._chain_ids(new_parent_id):
            raise CompanyCycleError(f"Setting parent_org_id={new_parent_id} would create a hierarchy cycle")
