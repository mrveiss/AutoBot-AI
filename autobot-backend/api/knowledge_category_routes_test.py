# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What each category route asks of the knowledge base, and what it refuses (#161, #411, #24445).

The routes and their error mapping are real; the knowledge base is an autospec of the
category methods.
"""

from unittest.mock import AsyncMock, create_autospec

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import knowledge_categories as mod
from auth_middleware import check_admin_permission
from knowledge.categories import CategoriesMixin

FACTS_PAGE = {"limit": 5, "offset": 10, "include_descendants": True}
MISSING = "Category not found: c1"

# method, url, request body, knowledge-base method, what it must be asked
ROUTES = {
    "create": (
        "post",
        "/categories",
        {"name": "tools"},
        "create_category",
        {"name": "tools", "parent_id": None, "description": None, "icon": None, "color": None},
    ),
    "tree": (
        "get",
        "/categories/tree?root_id=c1&max_depth=3&include_fact_counts=false",
        None,
        "get_category_tree",
        {"root_id": "c1", "max_depth": 3, "include_fact_counts": False},
    ),
    "get": ("get", "/categories/c1", None, "get_category", {"category_id": "c1"}),
    "by_path": ("get", "/categories/path/tech/python", None, "get_category_by_path", {"path": "tech/python"}),
    "update": (
        "put",
        "/categories/c1",
        {"name": "new"},
        "update_category",
        {"category_id": "c1", "name": "new", "description": None, "icon": None, "color": None},
    ),
    "delete": (
        "delete",
        "/categories/c1?recursive=true&reassign_to=c2",
        None,
        "delete_category",
        {"category_id": "c1", "recursive": True, "reassign_to": "c2"},
    ),
    "children": ("get", "/categories/c1/children", None, "get_children", {"category_id": "c1"}),
    "ancestors": ("get", "/categories/c1/ancestors", None, "get_ancestors", {"category_id": "c1"}),
    "facts": (
        "get",
        "/categories/c1/facts?limit=5&offset=10&include_descendants=true",
        None,
        "get_facts_in_category",
        {"category_id": "c1", **FACTS_PAGE},
    ),
    "assign": (
        "post",
        "/facts/f1/category",
        {"category_id": "c1"},
        "assign_fact_to_category",
        {"fact_id": "f1", "category_id": "c1"},
    ),
    "search": (
        "post",
        "/categories/search",
        {"path_pattern": "tech/*", "limit": 7},
        "search_categories_by_path",
        {"path_pattern": "tech/*", "limit": 7},
    ),
}

REFUSALS = [
    ("create", "Category path already exists: tools", 409),
    ("create", "Parent category not found", 404),
    ("create", "Invalid name", 400),
    ("tree", MISSING, 404),
    ("get", MISSING, 404),
    ("by_path", "Category path not found: tech/python", 404),
    ("update", MISSING, 404),
    ("update", "Category path already exists: new", 409),
    ("update", "Nothing to change", 400),
    ("delete", MISSING, 404),
    ("delete", "Category has children", 409),
    ("delete", "Cannot delete", 400),
    ("children", MISSING, 404),
    ("ancestors", MISSING, 404),
    ("facts", MISSING, 404),
    ("facts", "Store unavailable", 500),
    ("assign", "Fact not found", 404),
    ("assign", MISSING, 404),
    ("search", "Store unavailable", 500),
]


@pytest.fixture
def kb(monkeypatch):
    stand_in = create_autospec(CategoriesMixin, instance=True)
    monkeypatch.setattr(mod, "get_or_create_knowledge_base", AsyncMock(return_value=stand_in))
    return stand_in


@pytest.fixture
def client(kb):
    app = FastAPI()
    app.include_router(mod.router)
    app.dependency_overrides[check_admin_permission] = lambda: True
    return TestClient(app)


def _call(client, route: str):
    method, url, body, _, _ = ROUTES[route]
    return client.request(method.upper(), url, json=body)


@pytest.mark.parametrize("route", ROUTES)
def test_a_route_passes_the_request_on_and_answers_success(client, kb, route):
    *_, method_name, asked = ROUTES[route]
    getattr(kb, method_name).return_value = {"success": True}

    response = _call(client, route)

    assert (response.status_code, response.json()["status"]) == (200, "success")
    getattr(kb, method_name).assert_awaited_once_with(**asked)


@pytest.mark.parametrize("route, message, status", REFUSALS)
def test_a_failed_result_maps_to_its_status(client, kb, route, message, status):
    method_name = ROUTES[route][3]
    getattr(kb, method_name).return_value = {"success": False, "message": message}

    assert _call(client, route).status_code == status


@pytest.mark.parametrize(
    "method, url",
    [
        ("GET", "/categories/tree?root_id=a.b"),
        ("GET", "/categories/a.b"),
        ("PUT", "/categories/a.b"),
        ("DELETE", "/categories/a.b"),
        ("DELETE", "/categories/c1?reassign_to=a.b"),
        ("GET", "/categories/a.b/children"),
        ("GET", "/categories/a.b/ancestors"),
        ("GET", "/categories/a.b/facts"),
        ("POST", "/facts/a.b/category"),
    ],
)
def test_a_malformed_id_is_refused_before_the_knowledge_base(client, kb, method, url):
    body = {"PUT": {"name": "new"}, "POST": {"category_id": "c1"}}.get(method)

    assert client.request(method, url, json=body).status_code == 400
    assert kb.method_calls == []


@pytest.mark.parametrize("route", ROUTES)
def test_without_a_knowledge_base_a_route_fails(client, monkeypatch, route):
    monkeypatch.setattr(mod, "get_or_create_knowledge_base", AsyncMock(return_value=None))

    assert _call(client, route).status_code == 500
