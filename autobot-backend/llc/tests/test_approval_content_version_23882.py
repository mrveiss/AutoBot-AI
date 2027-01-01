# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A decision names the version of the approval that was read (#23882).

The real routes and services over SQLite: an outdated version changes nothing and answers 409, the check is
part of the claiming write, and a destructive approval is not decided without a version.
"""

# flake8: noqa: F811 -- fixtures imported from the support module are re-bound as parameters
from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api import approval_gates
from api.approval_decision_refusals import VERSION_REQUIRED, require_named_version
from api.schemas_approvals import APPROVAL_COMMENT_MAX_CHARS
from api.user_management.dependencies import get_db_session
from llc.models.enums import ApprovalType
from llc.services.approval import ApprovalHookError
from llc.tests.approval_enforcement_support_test import _edges  # noqa: F401 -- autouse fixture
from llc.tests.approval_enforcement_support_test import activity  # noqa: F401 -- fixture
from llc.tests.approval_enforcement_support_test import session_factory  # noqa: F401 -- fixture
from llc.tests.approval_enforcement_support_test import _BOARD, _ORG, _board_app, _live_member, _post, _request, _rows
from models.approval import (
    DESTRUCTIVE_APPROVAL_TYPES,
    Approval,
    ApprovalComment,
    ApprovalStatus,
    TaskApprovalLink,
)
from services import approval_gate_service
from services.approval_execution import registered_action_proposers
from services.approval_gate_service import ApprovalGateService
from services.approval_version import ApprovalContentChanged, content_version


@pytest_asyncio.fixture
async def factory(tmp_path):  # noqa: ANN001, ANN201
    # A file, so the decider and whoever changes the content hold two connections.
    eng = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/a.db")  # canonical: ignore py-adhoc-db-engine
    async with eng.begin() as conn:
        for model in (Approval, ApprovalComment, TaskApprovalLink):
            await conn.run_sync(model.__table__.create)
    with patch("events.bus.publish_event", AsyncMock()):
        yield async_sessionmaker(eng, expire_on_commit=False)  # canonical: ignore py-adhoc-db-engine
    await eng.dispose()


async def _stored(
    factory, approval_type: str = "workflow_gate", status: str = "pending", context: object = None
) -> uuid.UUID:
    async with factory() as session:
        row = Approval(title="t", description="as read", approval_type=approval_type, status=status)
        row.context = {"n": 1} if context is None else context
        session.add(row)
        await session.commit()
        return row.id


async def _row(factory, approval_id: uuid.UUID) -> Approval:
    async with factory() as session:
        return await session.get(Approval, approval_id)


async def _change(factory, approval_id: uuid.UUID, **values) -> None:
    async with factory() as session:
        await session.execute(update(Approval).where(Approval.id == approval_id).values(**values))
        await session.commit()


async def _untouched(factory, approval_id: uuid.UUID) -> None:
    row = await _row(factory, approval_id)
    assert (row.status, row.decided_by_user, row.decided_at) == ("pending", None, None)
    async with factory() as session:
        assert (await session.execute(select(ApprovalComment))).scalars().all() == []


async def _call(factory, method: str, path: str, body: dict | None = None):
    app = FastAPI()
    app.include_router(approval_gates.router, prefix="/api")

    async def _session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = _session
    app.dependency_overrides[approval_gates.get_current_user] = lambda: {
        "id": str(_BOARD),
        "username": "ann",
        "auth_method": "session",
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, f"/api/approval-gates/{path}", json=body)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "reject", "request-revision"])
async def test_an_outdated_version_changes_nothing_and_answers_409_with_the_new_content(factory, action) -> None:
    approval_id = await _stored(factory)
    read = (await _call(factory, "GET", str(approval_id))).json()["content_version"]
    await _change(factory, approval_id, description="rewritten")

    response = await _call(factory, "POST", f"{approval_id}/{action}", {"content_version": read, "comment": "ok"})

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["approval"]["description"] == "rewritten"
    assert detail["content_version"] == detail["approval"]["content_version"] != read
    await _untouched(factory, approval_id)


@pytest.mark.asyncio
async def test_the_version_that_was_read_decides(factory) -> None:
    approval_id = await _stored(factory, ApprovalType.DESTRUCTIVE_ACTION.value)
    read = (await _call(factory, "GET", str(approval_id))).json()["content_version"]

    response = await _call(factory, "POST", f"{approval_id}/approve", {"content_version": read})

    assert response.status_code == 200, response.text
    assert (await _row(factory, approval_id)).status == "approved"


@pytest.mark.asyncio
@pytest.mark.parametrize("approval_type", DESTRUCTIVE_APPROVAL_TYPES)
@pytest.mark.parametrize("action", ["approve", "reject", "request-revision"])
async def test_a_destructive_approval_is_not_decided_without_a_version(factory, approval_type, action) -> None:
    approval_id = await _stored(factory, approval_type)

    response = await _call(factory, "POST", f"{approval_id}/{action}", {})

    assert response.status_code == 409, response.text
    await _untouched(factory, approval_id)


@pytest.mark.asyncio
async def test_another_type_is_still_decided_without_a_version(factory) -> None:
    approval_id = await _stored(factory)
    assert (await _call(factory, "POST", f"{approval_id}/approve", {})).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [True, False])
async def test_a_change_between_the_review_and_the_write_is_not_approved(factory, named) -> None:
    """The second-person rule is judged on one content; the claim matches no other (the comment on #23882)."""
    approval_id = await _stored(factory)
    read = content_version(await _row(factory, approval_id)) if named else None

    async def _review_then_refresh(approval, session, decider) -> bool:
        await _change(factory, approval_id, context={"n": 2})
        return False

    with patch.object(approval_gate_service, "review_decision", _review_then_refresh):
        async with factory() as session:
            with pytest.raises(ApprovalContentChanged) as refused:
                await ApprovalGateService(session).approve(
                    approval_id, "ann", author_type="human", content_version=read
                )
    assert refused.value.approval.context == {"n": 2}
    await _untouched(factory, approval_id)


@pytest.mark.asyncio
async def test_a_status_change_after_the_read_is_a_new_version(factory) -> None:
    approval_id = await _stored(factory)
    read = content_version(await _row(factory, approval_id))
    await _change(factory, approval_id, status=ApprovalStatus.REVISION_REQUESTED.value)

    response = await _call(factory, "POST", f"{approval_id}/approve", {"content_version": read})

    assert response.status_code == 409, response.text
    assert (await _row(factory, approval_id)).status == "revision_requested"


async def _company_approval(session_factory, gate: ApprovalType) -> uuid.UUID:
    await _live_member(session_factory, _BOARD, "owner")
    return await _request(session_factory, gate, {"summary": "as read"})


def _decide_url(approval_id: uuid.UUID) -> str:
    return f"/api/llc/approvals/{approval_id}/decide"


@pytest.mark.asyncio
async def test_a_company_decision_on_an_outdated_version_is_409(session_factory) -> None:
    approval_id = await _company_approval(session_factory, ApprovalType.STRATEGY)
    (row,) = await _rows(session_factory, Approval)
    read = content_version(row)
    await _change(session_factory, approval_id, context={"summary": "rewritten"})
    app = _board_app(session_factory, user_id=_BOARD)

    response = await _post(app, _decide_url(approval_id), {"decision": "approved", "content_version": read})

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["approval"]["payload"] == {"summary": "rewritten"}
    (row,) = await _rows(session_factory, Approval)
    assert (row.status, row.decided_by_user) == ("pending", None)


@pytest.mark.asyncio
async def test_a_destructive_company_approval_needs_the_version(session_factory) -> None:
    approval_id = await _company_approval(session_factory, ApprovalType.DESTRUCTIVE_ACTION)
    app = _board_app(session_factory, user_id=_BOARD)

    unnamed = await _post(app, _decide_url(approval_id), {"decision": "rejected"})
    (row,) = await _rows(session_factory, Approval)
    assert (unnamed.status_code, row.status) == (409, "pending")

    body = {"decision": "rejected", "content_version": content_version(row)}
    named = await _post(app, _decide_url(approval_id), body)
    assert named.status_code == 200, named.text


def _refusal(response) -> dict:
    assert response.status_code == 409, response.text
    return response.json()["detail"]


@pytest.mark.asyncio
async def test_an_action_filed_as_a_workflow_gate_needs_the_version(factory) -> None:
    approval_id = await _stored(factory, context={"action": "test.action_23882"})

    assert _refusal(await _call(factory, "POST", f"{approval_id}/approve", {})) == {"message": VERSION_REQUIRED}
    await _untouched(factory, approval_id)

    read = (await _call(factory, "GET", str(approval_id))).json()["content_version"]
    response = await _call(factory, "POST", f"{approval_id}/approve", {"content_version": read})
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_a_company_action_filed_as_a_workflow_gate_needs_the_version(session_factory) -> None:
    await _live_member(session_factory, _BOARD, "owner")
    approval_id = await _request(session_factory, ApprovalType.WORKFLOW_GATE, {"action": "test.action_23882"})
    app = _board_app(session_factory, user_id=_BOARD)

    unnamed = await _post(app, _decide_url(approval_id), {"decision": "approved"})
    assert _refusal(unnamed) == {"message": VERSION_REQUIRED}
    (row,) = await _rows(session_factory, Approval)
    assert row.status == "pending"

    body = {"decision": "approved", "content_version": content_version(row)}
    named = await _post(app, _decide_url(approval_id), body)
    assert named.status_code == 200, named.text


def test_every_registered_action_needs_the_version() -> None:
    """Walks the registry the two routers fill on import, so a new action is covered without editing this."""
    actions = registered_action_proposers()
    assert actions
    for action in actions:
        row = Approval(approval_type="workflow_gate", context={"action": action})
        with pytest.raises(HTTPException):
            require_named_version(row, None)


@pytest.mark.parametrize("context", [{"action": ""}, {"action": 0}, {"action": ["x"]}, {"action": {}}, [], "text"])
def test_an_odd_action_or_context_needs_the_version(context) -> None:
    with pytest.raises(HTTPException) as refused:
        require_named_version(Approval(approval_type="workflow_gate", context=context), None)
    assert refused.value.status_code == 409


@pytest.mark.parametrize("context", [None, {}, {"n": 1}, {"action": None}])
def test_an_ordinary_gate_is_still_decided_without_a_version(context) -> None:
    require_named_version(Approval(approval_type="workflow_gate", context=context), None)


# The note typed with a decision is the decider's comment, written with the decision or not at all.


async def _people_comments(maker) -> list[tuple[str, str, str]]:
    rows = await _rows(maker, ApprovalComment)
    return [(r.author, r.author_type, r.body) for r in rows if r.author_type != "system"]


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approved", "rejected"])
async def test_a_company_decision_stores_the_note_and_answers_with_it(session_factory, decision) -> None:
    approval_id = await _company_approval(session_factory, ApprovalType.STRATEGY)
    app = _board_app(session_factory, user_id=_BOARD)

    response = await _post(app, _decide_url(approval_id), {"decision": decision, "note": "because"})

    assert response.status_code == 200, response.text
    assert await _people_comments(session_factory) == [(str(_BOARD), "human", "because")]
    assert [c["body"] for c in response.json()["comments"] if c["author_type"] == "human"] == ["because"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["approve", "reject", "request-revision"])
async def test_a_platform_decision_stores_the_comment_with_its_author(factory, action) -> None:
    approval_id = await _stored(factory)

    response = await _call(factory, "POST", f"{approval_id}/{action}", {"comment": "because"})

    assert response.status_code == 200, response.text
    assert await _people_comments(factory) == [("ann", "human", "because")]


@pytest.mark.asyncio
async def test_a_refused_company_decision_stores_no_note(session_factory) -> None:
    approval_id = await _company_approval(session_factory, ApprovalType.STRATEGY)
    app = _board_app(session_factory, user_id=_BOARD)
    url = _decide_url(approval_id)

    outdated = await _post(app, url, {"decision": "rejected", "note": "x", "content_version": "0" * 64})
    assert outdated.status_code == 409, outdated.text
    # A company approval has no revision round: neither spelling decides it, and no other status does.
    for other in ("changes_requested", "revision_requested", "pending", "withdrawn"):
        assert (await _post(app, url, {"decision": other, "note": "x"})).status_code == 422
    assert await _people_comments(session_factory) == []

    assert (await _post(app, url, {"decision": "approved"})).status_code == 200
    assert (await _post(app, url, {"decision": "rejected", "note": "late"})).status_code == 409
    assert await _people_comments(session_factory) == []


@pytest.mark.asyncio
async def test_a_decision_whose_action_fails_stores_no_note(session_factory) -> None:
    approval_id = await _company_approval(session_factory, ApprovalType.STRATEGY)
    app = _board_app(session_factory, user_id=_BOARD)
    failing = AsyncMock(side_effect=ApprovalHookError("cannot be applied"))

    with patch("llc.services.approval.run_post_decision_hook", failing):
        response = await _post(app, _decide_url(approval_id), {"decision": "approved", "note": "x"})

    assert failing.await_count == 1 and response.status_code != 200, response.text
    assert await _people_comments(session_factory) == []


@pytest.mark.asyncio
async def test_an_over_long_note_or_comment_is_refused(session_factory, factory) -> None:
    text = "x" * (APPROVAL_COMMENT_MAX_CHARS + 1)
    company_id = await _company_approval(session_factory, ApprovalType.STRATEGY)
    app = _board_app(session_factory, user_id=_BOARD)
    platform_id = await _stored(factory)

    company = await _post(app, _decide_url(company_id), {"decision": "rejected", "note": text})
    platform = await _call(factory, "POST", f"{platform_id}/reject", {"comment": text})

    assert (company.status_code, platform.status_code) == (422, 422)
    assert await _people_comments(session_factory) == []
    await _untouched(factory, platform_id)


# A decided approval is read back with its note: the history of the company page.


async def _listed(app, company_id: object, query: str = "") -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(f"/api/llc/approvals?company_id={company_id}{query}")


@pytest.mark.asyncio
async def test_a_decided_company_approval_is_read_back_with_its_note(session_factory) -> None:
    first = await _company_approval(session_factory, ApprovalType.STRATEGY)
    second = await _request(session_factory, ApprovalType.STRATEGY, {"summary": "second"})
    waiting = await _request(session_factory, ApprovalType.STRATEGY, {"summary": "waiting"})
    app = _board_app(session_factory, user_id=_BOARD)
    for approval_id, decision, note in ((first, "approved", "fine"), (second, "rejected", "too early")):
        decided = await _post(app, _decide_url(approval_id), {"decision": decision, "note": note})
        assert decided.status_code == 200, decided.text

    history = (await _listed(app, _ORG, "&decided=true")).json()

    assert [(row["id"], row["status"]) for row in history] == [(str(second), "rejected"), (str(first), "approved")]
    notes = [[c["body"] for c in row["comments"] if c["author_type"] == "human"] for row in history]
    assert notes == [["too early"], ["fine"]]
    assert {row["decided_by_agent_id"] for row in history} == {str(_BOARD)}
    assert [row["id"] for row in (await _listed(app, _ORG, "&decided=true&limit=1")).json()] == [str(second)]
    assert [row["id"] for row in (await _listed(app, _ORG)).json()] == [str(waiting)]


@pytest.mark.asyncio
async def test_the_decided_approvals_of_another_company_are_not_listed(session_factory) -> None:
    other = uuid.uuid4()
    async with session_factory() as session:
        row = Approval(title="t", approval_type="strategy", status="approved", company_id=other, context={})
        session.add(row)
        await session.commit()
    app = _board_app(session_factory, user_id=_BOARD)

    assert (await _listed(app, other, "&decided=true")).status_code == 404
    assert (await _listed(app, _ORG, "&decided=true")).json() == []
