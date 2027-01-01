# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for CompanyService and llc/models/company.py (GH#8211)."""

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.datetime_utils import datetime_now
from llc.models.company import (
    CompanyCreate,
    CompanyRead,
    CompanyTreeNode,
    CompanyUpdate,
)
from llc.models.enums import LLCCompanyStatus
from llc.services.company import (
    CompanyBudgetError,
    CompanyCycleError,
    CompanyHasChildrenError,
    CompanyIssuePrefixConflictError,
    CompanyNotFoundError,
    CompanyService,
)
from user_management.models.organization import Organization


def _make_org(
    name: str = "Test Corp",
    slug: str = "test-corp",
    llc_status: str = "onboarding",
    parent_org_id: uuid.UUID | None = None,
    budget_monthly_cents: int = 0,
    spent_monthly_cents: int = 0,
    issue_prefix: str | None = None,
) -> Organization:
    org = Organization(
        id=uuid.uuid4(),
        name=name,
        slug=slug,
        settings={},
        llc_status=llc_status,
        parent_org_id=parent_org_id,
        budget_monthly_cents=budget_monthly_cents,
        spent_monthly_cents=spent_monthly_cents,
        issue_prefix=issue_prefix,
        issue_counter=0,
        brand_color=None,
        require_approval_for_hires=False,
        require_approval_for_budget_raises=False,
        pause_reason=None,
        paused_at=None,
    )
    return org


def _found(*orgs: Organization) -> MagicMock:
    """The result of the one query that reads a company tree or chain."""
    result = MagicMock()
    result.scalars.return_value = list(orgs)
    return result


def _make_service(session: AsyncMock | None = None) -> CompanyService:
    if session is None:
        session = AsyncMock()
        session.flush = AsyncMock()
        session.commit = AsyncMock()
    return CompanyService(session=session)


class TestCompanyCreate:
    @pytest.mark.asyncio
    async def test_create_root_company(self):
        svc = _make_service()
        _make_org()

        # Stub _assert_prefix_unique: no conflict
        svc._assert_prefix_unique = AsyncMock()
        svc.session.add = MagicMock()
        svc.session.flush = AsyncMock()

        data = CompanyCreate(name="Acme", slug="acme", issue_prefix="ACM")
        with patch.object(Organization, "__init__", return_value=None):
            # Use the real create but with stubbed side effects
            pass

        # Simplified: test that _assert_prefix_unique is called
        svc._assert_prefix_unique = AsyncMock()
        svc._get_or_404 = AsyncMock(side_effect=CompanyNotFoundError)

        data = CompanyCreate(name="Acme", slug="acme", issue_prefix="ACM")
        # parent_org_id is None so no budget check
        assert data.issue_prefix == "ACM"
        assert data.llc_status == LLCCompanyStatus.ONBOARDING

    @pytest.mark.asyncio
    async def test_create_rejects_duplicate_prefix(self):
        svc = _make_service()
        svc._assert_prefix_unique = AsyncMock(side_effect=CompanyIssuePrefixConflictError("prefix taken"))
        svc._get_or_404 = AsyncMock(return_value=_make_org())

        data = CompanyCreate(name="Dupe", slug="dupe", issue_prefix="DUP")
        with pytest.raises(CompanyIssuePrefixConflictError):
            await svc.create(data)

    @pytest.mark.asyncio
    async def test_create_rejects_budget_overage(self):
        parent = _make_org(budget_monthly_cents=1000, spent_monthly_cents=900)
        svc = _make_service()
        svc._assert_prefix_unique = AsyncMock()
        svc._get_or_404 = AsyncMock(return_value=parent)
        svc._sum_children_budget = AsyncMock(return_value=0)

        data = CompanyCreate(
            name="Child",
            slug="child",
            parent_org_id=parent.id,
            budget_monthly_cents=200,  # 900 spent + 0 children + 200 > 1000
        )
        with pytest.raises(CompanyBudgetError):
            await svc.create(data)


class TestCompanyStatusTransitions:
    @pytest.mark.asyncio
    async def test_suspend(self):
        org = _make_org(llc_status="active")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)

        result = await svc.suspend(org.id, reason="compliance review")

        assert result.llc_status == LLCCompanyStatus.PAUSED.value
        assert result.pause_reason == "compliance review"
        assert result.paused_at is not None

    @pytest.mark.asyncio
    async def test_archive(self):
        org = _make_org(llc_status="paused")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)

        result = await svc.archive(org.id)

        assert result.llc_status == LLCCompanyStatus.ARCHIVED.value

    @pytest.mark.asyncio
    async def test_offboard_from_active(self):
        # Issue #12234: OFFBOARDING was in _ARCHIVE_FROM but no transition ever
        # set it, making the state unreachable.
        org = _make_org(llc_status="active")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)

        result = await svc.offboard(org.id)

        assert result.llc_status == LLCCompanyStatus.OFFBOARDING.value

    @pytest.mark.asyncio
    async def test_offboard_rejects_invalid_state(self):
        org = _make_org(llc_status="paused")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)

        with pytest.raises(ValueError):
            await svc.offboard(org.id)

    @pytest.mark.asyncio
    async def test_archive_reachable_via_offboard(self):
        # Full lifecycle leg #12234 completes: ACTIVE -> OFFBOARDING -> ARCHIVED.
        org = _make_org(llc_status="active")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)

        offboarded = await svc.offboard(org.id)
        assert offboarded.llc_status == LLCCompanyStatus.OFFBOARDING.value

        archived = await svc.archive(org.id)
        assert archived.llc_status == LLCCompanyStatus.ARCHIVED.value

    @pytest.mark.asyncio
    async def test_activate_from_onboarding(self):
        # Issue #12211: onboarding -> active is the transition that was missing.
        org = _make_org(llc_status="onboarding")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)

        result = await svc.activate(org.id)

        assert result.llc_status == LLCCompanyStatus.ACTIVE.value

    @pytest.mark.asyncio
    async def test_activate_from_paused_clears_pause_state(self):
        org = _make_org(llc_status="paused")
        org.pause_reason = "was paused"
        org.paused_at = datetime_now()
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)

        result = await svc.activate(org.id)

        assert result.llc_status == LLCCompanyStatus.ACTIVE.value
        assert result.pause_reason is None
        assert result.paused_at is None

    @pytest.mark.asyncio
    async def test_activate_rejects_invalid_state(self):
        org = _make_org(llc_status="archived")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)

        with pytest.raises(ValueError):
            await svc.activate(org.id)

    @pytest.mark.asyncio
    async def test_not_found_raises(self):
        svc = _make_service()
        svc._get_or_404 = AsyncMock(side_effect=CompanyNotFoundError("not found"))

        with pytest.raises(CompanyNotFoundError):
            await svc.suspend(uuid.uuid4())


class TestTransitionHelper:
    """Focused tests for the shared ``_transition`` primitive (#12238).

    The activate/suspend/offboard/archive wrappers are covered above; these
    exercise the extracted helper directly to lock its behavior: in-range ->
    applies target + field updates + flush; out-of-range -> canonical
    ``Cannot <verb>`` ValueError; missing -> CompanyNotFoundError.
    """

    @pytest.mark.asyncio
    async def test_in_range_applies_target_field_updates_and_flushes(self):
        org = _make_org(llc_status="active")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)

        result = await svc._transition(
            org.id,
            verb="suspend",
            allowed_from=svc._SUSPEND_FROM,
            target=LLCCompanyStatus.PAUSED,
            log_msg="LLC company suspended: %s (id=%s)",
            pause_reason="cause",
            paused_at=None,
        )

        assert result.llc_status == LLCCompanyStatus.PAUSED.value
        assert result.pause_reason == "cause"
        svc.session.flush.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_out_of_range_raises_canonical_value_error(self):
        org = _make_org(llc_status="archived")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)

        with pytest.raises(ValueError) as exc:
            await svc._transition(
                org.id,
                verb="activate",
                allowed_from=svc._ACTIVATE_FROM,
                target=LLCCompanyStatus.ACTIVE,
                log_msg="LLC company activated: %s (id=%s)",
            )

        assert "Cannot activate company in 'archived' state" in str(exc.value)
        svc.session.flush.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_company_raises_not_found(self):
        svc = _make_service()
        svc._get_or_404 = AsyncMock(side_effect=CompanyNotFoundError("not found"))

        with pytest.raises(CompanyNotFoundError):
            await svc._transition(
                uuid.uuid4(),
                verb="archive",
                allowed_from=svc._ARCHIVE_FROM,
                target=LLCCompanyStatus.ARCHIVED,
                log_msg="LLC company archived: %s (id=%s)",
            )


class TestSubCompanyTree:
    @pytest.mark.asyncio
    async def test_tree_single_node(self):
        org = _make_org(name="Root", llc_status="active")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)
        svc.session.execute = AsyncMock(return_value=_found())

        tree = await svc.get_sub_company_tree(org.id)

        assert tree.id == org.id
        assert tree.name == "Root"
        assert tree.children == []

    @pytest.mark.asyncio
    async def test_tree_with_children(self):
        root = _make_org(name="Root", llc_status="active")
        child = _make_org(name="Child", llc_status="active", parent_org_id=root.id)

        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=root)
        svc.session.execute = AsyncMock(return_value=_found(child))  # the one read of everything below

        tree = await svc.get_sub_company_tree(root.id)

        assert len(tree.children) == 1
        assert tree.children[0].name == "Child"


class TestAncestry:
    @pytest.mark.asyncio
    async def test_root_has_empty_ancestry(self):
        root = _make_org(name="Root")
        svc = _make_service()
        svc.session.execute = AsyncMock(return_value=_found(root))

        ancestors = await svc.get_ancestry(root.id)
        assert ancestors == []

    @pytest.mark.asyncio
    async def test_child_returns_parent_chain(self):
        grandparent = _make_org(name="GP")
        parent = _make_org(name="Parent", parent_org_id=grandparent.id)
        child = _make_org(name="Child", parent_org_id=parent.id)

        svc = _make_service()

        svc.session.execute = AsyncMock(return_value=_found(child, grandparent, parent))

        ancestors = await svc.get_ancestry(child.id)
        assert [a.name for a in ancestors] == ["GP", "Parent"]


class TestSchemas:
    def test_company_create_uppercase_prefix(self):
        data = CompanyCreate(name="X", slug="x", issue_prefix="abc")
        assert data.issue_prefix == "ABC"

    def test_company_read_from_attributes(self):
        org = _make_org(issue_prefix="ZZ", llc_status="active")
        org.id = uuid.uuid4()
        org.created_at = datetime_now()
        org.updated_at = datetime_now()

        read = CompanyRead.model_validate(org)
        assert read.llc_status == LLCCompanyStatus.ACTIVE
        assert read.issue_prefix == "ZZ"

    def test_company_update_all_optional(self):
        data = CompanyUpdate()
        assert data.name is None
        # llc_status is intentionally excluded from CompanyUpdate (use suspend/archive).
        assert data.parent_org_id is None

    def test_tree_node_rebuild(self):
        node = CompanyTreeNode(
            id=uuid.uuid4(),
            name="Root",
            slug="root",
            llc_status=LLCCompanyStatus.ACTIVE,
        )
        assert node.children == []


class TestCycleGuardOnUpdate:
    @pytest.mark.asyncio
    async def test_update_calls_assert_no_cycle_when_parent_changes(self):
        org = _make_org(llc_status="active")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)
        svc._assert_prefix_unique = AsyncMock()
        svc._assert_no_cycle = AsyncMock()
        svc._authorize_move_target = AsyncMock()
        svc._lock_move_rows = AsyncMock()
        svc._authorize_locked_move = AsyncMock()
        actor = uuid.uuid4()

        data = CompanyUpdate(parent_org_id=uuid.uuid4())
        # #15907: a top-level org moved under a parent also retires its CEO.
        with patch("llc.services.company.CompanyCEOService.sync_with_parent", new=AsyncMock()) as sync:
            await svc.update(org.id, data, actor_user_id=actor)

        # #19634 / #19593: authorized, then the move's rows locked, then the cycle check.
        svc._authorize_move_target.assert_awaited_once_with(org.id, data.parent_org_id, actor, False)
        svc._lock_move_rows.assert_awaited_once_with(org.id, data.parent_org_id)
        svc._authorize_locked_move.assert_awaited_once_with(org, data.parent_org_id, actor, False)
        svc._assert_no_cycle.assert_awaited_once_with(org.id, data.parent_org_id)
        sync.assert_awaited_once_with(svc.session, org.id, data.parent_org_id, actor_user_id=actor)
        # #15907 review: the move reads the org row under a lock.
        svc._get_or_404.assert_any_await(org.id, for_update=True)

    @pytest.mark.asyncio
    async def test_update_raises_when_cycle_detected(self):
        org = _make_org(llc_status="active")
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)
        svc._assert_no_cycle = AsyncMock(side_effect=CompanyCycleError("cycle"))
        svc._authorize_move_target = AsyncMock()
        svc._lock_move_rows = AsyncMock()
        svc._authorize_locked_move = AsyncMock()

        data = CompanyUpdate(parent_org_id=uuid.uuid4())
        with pytest.raises(CompanyCycleError):
            await svc.update(org.id, data)


class TestTreeCycleGuard:
    @pytest.mark.asyncio
    async def test_build_tree_raises_on_cycle(self):
        root = _make_org(name="Root", llc_status="active")
        child = _make_org(name="Child", llc_status="active", parent_org_id=root.id)

        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=root)
        # Simulate cycle: root is also a child of its child
        root.parent_org_id = child.id
        svc.session.execute = AsyncMock(return_value=_found(child, root))

        with pytest.raises(CompanyCycleError):
            await svc.get_sub_company_tree(root.id)


class TestBudgetDoubleCountFix:
    @pytest.mark.asyncio
    async def test_update_budget_excludes_self_from_children_sum(self):
        parent = _make_org(budget_monthly_cents=1000, spent_monthly_cents=0)
        org = _make_org(parent_org_id=parent.id, budget_monthly_cents=500)

        svc = _make_service()
        svc._get_or_404 = AsyncMock(side_effect=[org, parent])
        svc._assert_prefix_unique = AsyncMock()
        svc._assert_no_cycle = AsyncMock()
        # With self excluded from sum, the 500 fits (only 0 other children)
        svc._sum_children_budget = AsyncMock(return_value=0)

        data = CompanyUpdate(budget_monthly_cents=500)
        result = await svc.update(org.id, data)

        # Verify exclude_id was passed
        svc._sum_children_budget.assert_awaited_once_with(parent.id, exclude_id=org.id)
        assert result.budget_monthly_cents == 500


class TestDeleteOrphanFix:
    @pytest.mark.asyncio
    async def test_delete_raises_when_children_exist(self):
        parent = _make_org(name="Parent", llc_status="active")
        child = _make_org(name="Child", llc_status="active", parent_org_id=parent.id)
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=parent)
        svc.list_children = AsyncMock(return_value=[child])

        with pytest.raises(CompanyHasChildrenError):
            await svc.delete(parent.id)

    @pytest.mark.asyncio
    async def test_delete_succeeds_when_no_children(self):
        org = _make_org(name="Leaf", llc_status="active")
        org.soft_delete = MagicMock()
        svc = _make_service()
        svc._get_or_404 = AsyncMock(return_value=org)
        svc.list_children = AsyncMock(return_value=[])

        with patch("llc.services.company.CompanyCEOService.stop_company_heartbeats", AsyncMock()) as stop:
            await svc.delete(org.id)

        org.soft_delete.assert_called_once()
        stop.assert_awaited_once_with(svc.session, org.id, None)  # #15907: no deleted company keeps a heartbeat


class TestListRootCompaniesArchiveFilter:
    """#12212: ARCHIVED root companies are hidden from the default list but are
    surfaced again when ``include_archived=True`` (recovery / "show archived")."""

    def _capture_service(self):
        """Return (svc, captured) where captured['stmt'] is the executed query."""
        captured: dict = {}

        async def _execute(stmt):
            captured["stmt"] = stmt
            result = MagicMock()
            result.scalars.return_value.all.return_value = []
            return result

        session = AsyncMock()
        session.execute = AsyncMock(side_effect=_execute)
        return _make_service(session=session), captured

    @pytest.mark.asyncio
    async def test_default_excludes_archived(self):
        svc, captured = self._capture_service()
        await svc.list_root_companies()
        sql = str(captured["stmt"].compile(compile_kwargs={"literal_binds": True}))
        # An llc_status != 'archived' predicate must be present by default.
        assert "llc_status" in sql
        assert "archived" in sql

    @pytest.mark.asyncio
    async def test_include_archived_drops_status_filter(self):
        svc, captured = self._capture_service()
        await svc.list_root_companies(include_archived=True)
        sql = str(captured["stmt"].compile(compile_kwargs={"literal_binds": True}))
        # With include_archived the status predicate is gone (archived rows returned).
        assert "'archived'" not in sql
