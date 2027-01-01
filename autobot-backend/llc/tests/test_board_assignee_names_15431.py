# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Board, backlog and work-item answers name the assignee, once per kind and only from the company (#15431).

``boardCardContract.json`` is read here and by ``KanbanBoardView.items.test.ts``: this file proves the
board endpoint builds exactly that card, the other that such a card shows the avatar and the PR mark.
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from api.user_management.dependencies import get_current_user, require_org_context
from llc.api import backlog as backlog_api
from llc.api import boards as boards_api
from llc.api import work_items as work_items_api
from llc.deps import get_session
from llc.models.enums import MembershipRole, WorkItemPriority, WorkItemStatus, WorkItemType
from llc.models.membership import LLCCompanyMembership
from llc.models.work_item import LLCWorkItem
from llc.services.assignee_names import assignee_names
from llc.tests import _e2e_harness as harness
from models.agent_org import AgentOrgNode
from user_management.models.user import User
from user_management.services import TenantContext

pytestmark = pytest.mark.asyncio

_CONTRACT = json.loads(
    (Path(__file__).resolve().parents[3] / "autobot-frontend/src/views/llc/boardCardContract.json").read_text(
        encoding="utf-8"
    )
)
_COMPANY = uuid.uuid4()
_ELSEWHERE = uuid.uuid4()
_AGENT = uuid.UUID(_CONTRACT["assignee_agent_id"])
_FOREIGN_AGENT = uuid.uuid4()
_DELETED_AGENT = uuid.uuid4()
_PERSON = uuid.uuid4()
_HANDLE_ONLY = uuid.uuid4()
_LEFT = uuid.uuid4()  # has an account, and belongs to another company only
_NO_ACCOUNT = uuid.uuid4()  # a membership whose user row is gone


def _user(user_id: uuid.UUID, username: str, display_name: str | None = None) -> User:
    return User(id=user_id, email=f"{username}@e.test", username=username, display_name=display_name, is_active=True)


def _seed_rows() -> list:
    members = [(_COMPANY, _PERSON), (_COMPANY, _HANDLE_ONLY), (_ELSEWHERE, _LEFT), (_COMPANY, _NO_ACCOUNT)]
    return [
        _user(_PERSON, "pat", "Pat Person"),
        _user(_HANDLE_ONLY, "handle"),
        _user(_LEFT, "gone", "Gone Person"),
        AgentOrgNode(id=_AGENT, agent_id="agent-15431", name="Ada Agent", company_id=_COMPANY),
        AgentOrgNode(id=_FOREIGN_AGENT, agent_id="agent-other", name="Other Agent", company_id=_ELSEWHERE),
        *(LLCCompanyMembership(company_id=c, user_id=u, role=MembershipRole.MEMBER) for c, u in members),
    ]


@pytest_asyncio.fixture
async def factory():  # noqa: ANN201
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")  # canonical: ignore py-adhoc-db-engine (test-local)
    await harness.create_loop_schema(engine)
    make = async_sessionmaker(  # canonical: ignore py-adhoc-db-engine (test-local session factory)
        engine, expire_on_commit=False, class_=AsyncSession
    )
    async with make() as session:
        session.add_all(_seed_rows())
        await session.commit()
    yield make
    await engine.dispose()


@contextmanager
def _statements(factory):  # noqa: ANN001, ANN202
    """The SQL sent while the block runs."""
    sent: list = []

    def _record(_conn, _cursor, statement, *_rest) -> None:  # noqa: ANN001
        sent.append(statement)

    engine = factory.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", _record)
    try:
        yield sent
    finally:
        event.remove(engine, "before_cursor_execute", _record)


def _client(factory, router) -> httpx.AsyncClient:  # noqa: ANN001
    app = FastAPI()
    app.include_router(router)

    async def _session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_current_user] = lambda: {"id": str(_PERSON), "auth_method": "session"}
    app.dependency_overrides[require_org_context] = lambda: TenantContext(
        org_id=_COMPANY, user_id=_PERSON, is_platform_admin=False
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _card(agent: uuid.UUID | None = None, user: uuid.UUID | None = None, **changed) -> SimpleNamespace:  # noqa: ANN003
    kind = "agent" if agent else ("user" if user else None)
    fields = {
        "id": str(uuid.uuid4()), "identifier": "WI-1", "title": "t", "type": "task", "status": "ready",
        "priority": "medium", "story_points": None, "linked_pr_urls": [],
        "assignee_agent_id": agent, "assignee_user_id": user, "assignee_type": kind,
    }  # fmt: skip
    return SimpleNamespace(**{**fields, **changed})


def _contract_item() -> SimpleNamespace:
    keys = ("id", "identifier", "title", "type", "status", "priority", "story_points", "linked_pr_urls")
    return _card(agent=_AGENT, **{key: _CONTRACT[key] for key in keys})


async def _board_cards(factory, items: list) -> list:  # noqa: ANN001
    board = MagicMock(company_id=_COMPANY, project_id=None, sprint_id=None, type="kanban", columns=[])
    board.name, board.created_at, board.updated_at = "Board", None, None
    column = {"id": "col-ready", "name": "Ready", "position": 0, "status_filter": ["ready"], "wip_limit": None}
    result = {"board": board, "columns": [{**column, "items": items}]}
    with (
        patch("llc.services.board.BoardService.get_board", new=AsyncMock(return_value=board)),
        patch("llc.services.board.BoardService.get_board_items", new=AsyncMock(return_value=result)),
    ):
        async with _client(factory, boards_api.router) as client:
            response = await client.get(f"/boards/{uuid.uuid4()}/items")
    assert response.status_code == 200, response.text
    return response.json()["columns"][0]["items"]


async def test_the_board_builds_the_card_the_frontend_is_tested_with(factory) -> None:  # noqa: ANN001
    assert await _board_cards(factory, [_contract_item()]) == [_CONTRACT]


async def test_each_assignee_is_named_only_if_the_company_has_them(factory) -> None:  # noqa: ANN001
    items = [
        _card(agent=_AGENT),
        _card(user=_PERSON),
        _card(user=_HANDLE_ONLY),
        _card(),
        _card(user=_LEFT),
        _card(user=_NO_ACCOUNT),
        _card(agent=_FOREIGN_AGENT),
        _card(agent=_DELETED_AGENT),
    ]

    cards = await _board_cards(factory, items)

    assert [c["assignee_name"] for c in cards] == ["Ada Agent", "Pat Person", "handle", None, None, None, None, None]
    assert [c["linked_pr_urls"] for c in cards] == [[]] * len(items)


async def test_many_cards_cost_one_query_for_people_and_one_for_agents(factory) -> None:  # noqa: ANN001
    items = [_card(agent=_AGENT) for _ in range(3)] + [_card(user=_PERSON) for _ in range(3)]
    items += [_card(user=_HANDLE_ONLY), _card(agent=_FOREIGN_AGENT)]

    with _statements(factory) as sent:
        await _board_cards(factory, items)

    assert len(sent) == 2, sent


async def test_the_move_answer_carries_both_fields(factory) -> None:  # noqa: ANN001
    board = MagicMock(company_id=_COMPANY)
    with (
        patch("llc.services.board.BoardService.get_board", new=AsyncMock(return_value=board)),
        patch("llc.services.board.BoardService.move_item", new=AsyncMock(return_value=_contract_item())),
    ):
        async with _client(factory, boards_api.router) as client:
            body = {"work_item_id": _CONTRACT["id"], "column_id": _CONTRACT["column_id"]}
            response = await client.post(f"/boards/{uuid.uuid4()}/move", json=body)

    assert response.status_code == 200, response.text
    assert response.json() == _CONTRACT


async def _store_items(factory, *users: uuid.UUID) -> None:  # noqa: ANN001
    async with factory() as session:
        for number, user in enumerate(users):
            session.add(
                LLCWorkItem(
                    id=uuid.uuid4(), company_id=_COMPANY, type=WorkItemType.TASK, identifier=f"T-{number}",
                    title="t", status=WorkItemStatus.BACKLOG, priority=WorkItemPriority.MEDIUM, labels=[],
                    linked_pr_urls=[], requires_approval_before=[], backlog_position=number, needs_triage=False,
                    assignee_user_id=user, assignee_type="user",
                )  # fmt: skip
            )
        await session.commit()


@pytest.mark.parametrize(
    ("router", "url"),
    [(work_items_api.router, "/work-items"), (backlog_api.router, "/backlog")],
    ids=["work-items-list", "backlog"],
)
async def test_the_lists_name_their_assignees_in_one_batch(factory, router, url) -> None:  # noqa: ANN001
    await _store_items(factory, _PERSON, _HANDLE_ONLY, _LEFT)

    with _statements(factory) as sent:
        async with _client(factory, router) as client:
            response = await client.get(url, params={"company_id": str(_COMPANY)})

    assert response.status_code == 200, response.text
    body = response.json()
    rows = body["items"] if isinstance(body, dict) else body
    assert {r["identifier"]: r["assignee_name"] for r in rows} == {"T-0": "Pat Person", "T-1": "handle", "T-2": None}
    assert sum("FROM users" in statement for statement in sent) == 1, sent


async def test_the_single_item_display_names_nobody_outside_the_company(factory) -> None:  # noqa: ANN001
    async with factory() as session:
        inside = await work_items_api._assignee_display(_card(user=_PERSON, company_id=_COMPANY), session)
        outside = await work_items_api._assignee_display(_card(agent=_FOREIGN_AGENT, company_id=_COMPANY), session)

    assert inside["name"] == "Pat Person"
    assert outside == {"type": "agent", "id": str(_FOREIGN_AGENT), "display_name": None, "name": None}


async def test_an_id_still_held_as_the_request_string_is_named(factory) -> None:  # noqa: ANN001
    """PATCH sets the id as a string and answers before any reload."""
    async with factory() as session:
        item = _card(user=str(_PERSON), company_id=_COMPANY)
        assert (await work_items_api._assignee_display(item, session))["name"] == "Pat Person"


@pytest.mark.parametrize("company_id", [None, "not-a-company"])
async def test_nobody_is_named_when_the_company_cannot_be_read(factory, company_id) -> None:  # noqa: ANN001
    async with factory() as session:
        session.add(AgentOrgNode(id=_DELETED_AGENT, agent_id="agent-no-company", name="Stray", company_id=None))
        await session.commit()
        items = [_card(user=_PERSON), _card(agent=_DELETED_AGENT)]

        assert await assignee_names(session, company_id, items) == {}
