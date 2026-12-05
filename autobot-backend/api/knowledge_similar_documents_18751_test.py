# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18751: GET /api/knowledge_base/documents/{id}/similar, through the real router and read filter."""

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import knowledge_suggestions
from auth_middleware import get_current_user
from testkit.read_path_fakes_16665 import PRIVATE_B, SHARED, FakeKB

ALICE, BOB = {"user_id": "alice"}, {"user_id": "bob"}


class _RecordingKB(FakeKB):
    def __init__(self):
        super().__init__()
        self.search_calls = []

    async def search(self, *args, **kwargs):
        self.search_calls.append(kwargs)
        return await super().search(*args, **kwargs)


def _get(user, path, kb=None):
    app = FastAPI()
    app.include_router(knowledge_suggestions.router, prefix="/api/knowledge_base")
    app.dependency_overrides[get_current_user] = lambda: user
    kb = kb or FakeKB()
    with (
        patch.object(knowledge_suggestions, "get_knowledge_base", AsyncMock(return_value=kb)),
        patch("services.audit_logger.audit_log", new=AsyncMock(return_value=True)),
    ):
        return TestClient(app).get(f"/api/knowledge_base/documents/{path}")


def test_similar_returns_readable_neighbours_without_the_document_itself():
    kb = _RecordingKB()
    response = _get(ALICE, "f-a/similar?limit=5", kb)

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert [r["content"] for r in body["results"]] == [SHARED]  # not f-a itself, not bob's private fact
    assert PRIVATE_B not in response.text
    assert kb.search_calls[0]["mode"] == "vector"


def test_similar_404_for_unknown_document():
    response = _get(ALICE, "does-not-exist/similar")

    assert response.status_code == 404


def test_similar_404_for_a_document_the_caller_cannot_read():
    unreadable = _get(BOB, "f-a/similar")
    absent = _get(BOB, "does-not-exist/similar")

    assert unreadable.status_code == 404
    assert unreadable.json() == absent.json()  # an existing private id is indistinguishable from an absent one


@pytest.mark.parametrize("limit", ["0", "9999"])
def test_similar_rejects_out_of_range_limit(limit):
    assert _get(ALICE, f"f-a/similar?limit={limit}").status_code == 422
