# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Workflow Planner: who may hold a lock, whose goal gets renamed, and revision edge cases (#19934)."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

import pytest

from llc.models.enums import MembershipRole
from llc.models.goal import LLCGoal
from llc.models.membership import LLCCompanyMembership
from llc.models.role_assignment import LLCRoleAssignment
from llc.services.authz import NotAuthorisedError
from llc.services.company_os import plan_store
from llc.services.company_os.plans import CompanyOsPlanService
from llc.tests import test_company_os_workflow_plans_19934 as base
from llc.tests.test_company_os_workflow_plans_19934 import (
    BREAKDOWN,
    COMPANY_A,
    MEMBER_A,
    METRIC,
    ONE,
    PREFIX,
    _client,
    _measure,
)

pytestmark = pytest.mark.asyncio

GUEST_A = uuid.uuid4()

#: The sibling module's fixtures: the same schema, plan and clients.
_planner_on, factory, ctx = base._planner_on, base.factory, base.ctx


async def test_a_refused_metric_write_takes_no_row_lock(ctx):
    _, _, factory = ctx
    async with factory() as session:
        with patch.object(plan_store, "load_writable", AsyncMock()) as lock:
            with pytest.raises(NotAuthorisedError):
                await CompanyOsPlanService().put_metric(
                    session, COMPANY_A, "intake", "s1", actor=MEMBER_A, frequency=(1, "per_week"), duration=(1, "hours")
                )
    lock.assert_not_awaited()


async def test_linking_someone_elses_goal_does_not_rename_it(ctx):
    admin, _, factory = ctx
    await _measure(admin)
    async with factory() as s:
        goal = LLCGoal(id=uuid.uuid4(), company_id=str(COMPANY_A), title="Theirs", level="key_result", status="active")
        s.add(goal)
        await s.commit()
    assert (await admin.put(f"{PREFIX}/intake/one-number", json={**ONE, "goal_id": str(goal.id)})).status_code == 200
    assert (await admin.put(f"{PREFIX}/intake/one-number", json={**ONE, "title": "Renamed"})).status_code == 200
    async with factory() as s:
        assert (await s.get(LLCGoal, goal.id)).title == "Theirs"


async def test_renaming_the_one_number_renames_the_goal_the_plan_made(ctx):
    admin, _, factory = ctx
    await _measure(admin)
    one = (await admin.put(f"{PREFIX}/intake/one-number", json={**ONE, "title": "Renamed"})).json()["one_number"]
    async with factory() as s:
        assert (await s.get(LLCGoal, uuid.UUID(one["goal_id"]))).title == "Renamed"


async def test_revision_zero_is_a_404_not_the_latest(ctx):
    admin, _, _ = ctx
    assert (await admin.get(f"{PREFIX}/intake/revisions/0")).status_code == 404


async def _move_one_number_to_s1(admin, breakdown=BREAKDOWN, policies=None):
    await admin.put(f"{PREFIX}/intake/one-number", json=ONE)
    assert (await admin.put(f"{PREFIX}/intake/steps/s2/breakdown", json=breakdown)).status_code == 200
    if policies:
        assert (await admin.put(f"{PREFIX}/intake/approval-policies", json=policies)).status_code == 200
    return await admin.put(f"{PREFIX}/intake/one-number", json={**ONE, "step_key": "s1"})


async def test_moving_the_one_number_removes_the_old_steps_sub_steps(ctx):
    """#19995 AC2: the sub-steps belong to the step that was chosen, so they leave with the move."""
    admin, _, _ = ctx
    await _measure(admin)
    moved = await _move_one_number_to_s1(admin)
    assert moved.status_code == 200
    body = (await admin.get(f"{PREFIX}/intake")).json()
    assert body["one_number"]["step_key"] == "s1" and body["sub_steps"] == []


async def test_a_move_clears_the_edge_case_and_policy_pointing_at_a_removed_sub_step(ctx):
    """#19995 AC2: what pointed at a removed sub-step keeps its place but loses the pointer."""
    admin, _, _ = ctx
    await _measure(admin)
    case = dict(BREAKDOWN["edge_cases"][0], sub_step_key="p1")
    policies = {"policies": [{"key": "gate-1", "sub_step_keys": ["p2"]}]}
    moved = await _move_one_number_to_s1(admin, {**BREAKDOWN, "edge_cases": [case]}, policies)
    assert moved.status_code == 200
    body = (await admin.get(f"{PREFIX}/intake")).json()
    assert [(c["key"], c["sub_step_key"]) for c in body["edge_cases"]] == [("e1", None)]
    assert [p["sub_step_keys"] for p in body["approval_policies"]] == [[]]


async def test_edge_case_keys_are_unique_across_steps(ctx):
    """#19995 AC1: an edge case stays on its step through a move, so its key cannot be reused on the new one."""
    admin, _, _ = ctx
    await _measure(admin)
    await _move_one_number_to_s1(admin)
    clash = {"sub_steps": [], "edge_cases": BREAKDOWN["edge_cases"]}
    r = await admin.put(f"{PREFIX}/intake/steps/s1/breakdown", json=clash)
    assert r.status_code == 422 and "another step" in r.text


async def test_a_guest_holding_the_lane_role_cannot_write_a_metric(ctx):
    """#19995 AC3: the lane role needs a membership that may write, not just any membership."""
    _, role, factory = ctx
    async with factory() as s:
        guest = MembershipRole.GUEST.value
        s.add(LLCCompanyMembership(id=uuid.uuid4(), company_id=COMPANY_A, user_id=GUEST_A, role=guest))
        s.add(
            LLCRoleAssignment(
                id=uuid.uuid4(), company_id=COMPANY_A, role_id=role, holder_type="user", holder_user_id=GUEST_A
            )
        )
        await s.commit()
    guest = _client(factory, COMPANY_A, GUEST_A)
    assert (await guest.put(f"{PREFIX}/intake/steps/s1/metric", json=METRIC)).status_code == 403
