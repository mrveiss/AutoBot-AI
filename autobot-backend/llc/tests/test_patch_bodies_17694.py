# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""PATCH on the portfolio, program, project and sprint routes: null clears, a wrong status is a 422 (#17694)."""

import uuid
from datetime import date
from types import SimpleNamespace

import pytest

from llc.api.sprints import SprintUpdate
from llc.models.enums import PlanGroupStatus, ProjectWorkStatus, SprintStatus
from llc.models.sprint import LLCPortfolio, LLCProgram, LLCProject
from llc.tests import test_sprints_idor as routes

_ORG = str(uuid.uuid4())


@pytest.fixture(autouse=True)
def _stop_patches():
    """``_make_app`` starts patches it does not stop."""
    yield
    routes.patch.stopall()


def _patch(kind, body, **app):
    return routes._make_app(_ORG, **app).patch(f"/{kind}/{uuid.uuid4()}", json=body)


@pytest.mark.parametrize("wrong", ["in-progress", "In_Progress", "done"])
def test_a_near_miss_project_status_is_refused_with_the_allowed_values(wrong):
    resp = _patch("projects", {"status": wrong})
    assert resp.status_code == 422
    assert "in_progress" in resp.text


@pytest.mark.parametrize("status", [s.value for s in ProjectWorkStatus])
def test_every_project_status_is_accepted_and_stored_as_its_value(status):
    resp = _patch("projects", {"status": status}, platform_admin=True)  # a status change needs authority
    assert resp.status_code == 200
    assert resp.json()["status"] == status


@pytest.mark.parametrize("kind", ["portfolios", "programs"])
def test_a_portfolio_and_a_program_refuse_a_status_their_column_does_not_have(kind):
    assert _patch(kind, {"status": "in_progress"}).status_code == 422
    assert _patch(kind, {"status": "paused"}).json()["status"] == "paused"


def test_null_clears_the_target_date_and_a_field_left_out_stays(monkeypatch):
    make = routes._make_project

    def _dated(*args, **kwargs):
        row = make(*args, **kwargs)
        row.target_date, row.description = date(2026, 3, 1), "kept"
        return row

    monkeypatch.setattr(routes, "_make_project", _dated)
    assert _patch("projects", {"name": "n"}).json()["target_date"] == "2026-03-01"
    cleared = _patch("projects", {"target_date": None})
    assert cleared.status_code == 200
    assert cleared.json()["target_date"] is None
    assert cleared.json()["description"] == "kept"


@pytest.mark.parametrize(
    "kind, field",
    [
        ("portfolios", "name"),
        ("portfolios", "status"),
        ("programs", "name"),
        ("programs", "status"),
        ("projects", "name"),
        ("projects", "status"),
        ("sprints", "name"),
        ("sprints", "committed_points"),
        ("sprints", "velocity_actual"),
        ("sprints", "capacity_points"),
    ],
)
def test_a_column_that_cannot_be_empty_refuses_null(kind, field):
    resp = _patch(kind, {field: None})
    assert resp.status_code == 422
    assert field in resp.text


def test_a_sprint_can_be_patched():
    """The route read ``body.status``, a field its schema does not have, so every sprint PATCH was a 500."""
    resp = _patch("sprints", {"goal_description": "ship it"})
    assert resp.status_code == 200
    assert resp.json()["goal_description"] == "ship it"


@pytest.mark.parametrize("status", [s.value for s in SprintStatus])
def test_a_sprint_status_is_moved_by_its_lifecycle_and_not_by_patch(status):
    refused = _patch("sprints", {"status": status})
    assert refused.status_code == 422
    assert "lifecycle" in refused.text


def test_the_velocity_reaches_its_integer_column_as_an_integer():
    """A float is refused by the driver, and JSON ``40`` used to become ``40.0``."""
    row = SimpleNamespace()
    SprintUpdate(velocity_actual=40).apply_to(row)
    assert row.velocity_actual == 40
    assert isinstance(row.velocity_actual, int)


def test_a_program_cannot_be_moved_under_another_companys_portfolio():
    body = {"portfolio_id": str(uuid.uuid4())}
    assert _patch("programs", body, portfolio_company_id=str(uuid.uuid4())).status_code == 404
    assert _patch("programs", body).status_code == 200


@pytest.mark.parametrize(
    "model, statuses",
    [(LLCPortfolio, PlanGroupStatus), (LLCProgram, PlanGroupStatus), (LLCProject, ProjectWorkStatus)],
)
def test_the_column_and_the_request_share_one_list_of_values(model, statuses):
    assert model.__table__.c.status.type.enums == [s.value for s in statuses]
