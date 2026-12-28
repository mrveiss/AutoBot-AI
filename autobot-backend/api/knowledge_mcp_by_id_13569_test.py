# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#13569: a knowledge resource read by id returns that fact or nothing, and the vector operations answer honestly."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api import knowledge_mcp
from testkit.read_path_fakes_16665 import PRIVATE_A, SHARED, FakeKB, all_facts

ALICE = {"user_id": "alice"}
BOB = {"user_id": "bob"}
KINDS = [("doc", "Document"), ("chunk", "Chunk")]


def _kb() -> FakeKB:
    """A KB whose semantic search ranks another fact first, whatever text it is given."""
    kb = FakeKB()
    shared_first = sorted(all_facts(), key=lambda fact: fact["content"] != SHARED)
    kb.search = AsyncMock(return_value=shared_first)
    return kb


async def _read(uri: str, user: dict, kb) -> dict:
    with patch.object(knowledge_mcp, "get_knowledge_base_async", return_value=kb):
        return await knowledge_mcp.read_kb_resource({"uri": uri}, user)


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "_label"), KINDS)
async def test_a_read_by_id_returns_the_fact_asked_for_not_the_nearest_one(kind: str, _label: str) -> None:
    kb = _kb()
    assert (await kb.search())[0]["content"] == SHARED, "control: a search would answer with another fact"
    kb.search.reset_mock()

    response = await _read(f"kb://{kind}/f-a", ALICE, kb)

    assert response["content"] == PRIVATE_A
    kb.search.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "label"), KINDS)
async def test_another_users_private_fact_answers_like_a_missing_one(kind: str, label: str) -> None:
    hidden = await _read(f"kb://{kind}/f-a", BOB, _kb())
    missing = await _read(f"kb://{kind}/nope", BOB, _kb())

    assert hidden == {"success": False, "error": f"{label} not found: f-a"}
    assert missing == {"success": False, "error": f"{label} not found: nope"}


@pytest.mark.asyncio
async def test_a_superseded_fact_is_not_served_by_id() -> None:
    kb = _kb()
    fact = kb.get_fact("f-a")
    fact["metadata"]["is_active"] = False
    kb.get_fact = lambda _fact_id: fact

    assert (await _read("kb://doc/f-a", ALICE, kb))["success"] is False


async def _vector_op(operation: str, client) -> dict:
    kb = MagicMock()
    kb.redis_index_name = "idx"
    with (
        patch.object(knowledge_mcp, "get_knowledge_base_async", return_value=kb),
        patch.object(knowledge_mcp, "get_vectors_redis_client", return_value=client),
    ):
        return await knowledge_mcp.mcp_redis_vector_operations({"operation": operation}, {"user_id": "u"})


@pytest.mark.asyncio
async def test_vector_info_reads_through_the_client_it_is_given() -> None:
    client = MagicMock(spec=["info", "dbsize"])  # a redis client has no get_connection
    client.info.return_value = {"used_memory_human": "2M"}
    client.dbsize.return_value = 7

    response = await _vector_op("info", client)

    assert response["data"] == {"used_memory": "2M", "total_keys": 7, "vector_index": "idx"}


@pytest.mark.asyncio
async def test_reindex_says_it_is_not_available_and_touches_nothing() -> None:
    client = MagicMock()

    response = await _vector_op("reindex", client)

    assert response["success"] is False
    assert response["error"] == "Reindexing is not available through this tool"
    assert client.method_calls == []


@pytest.mark.asyncio
async def test_backup_reports_nothing_done_and_names_the_route_that_does_it() -> None:
    client = MagicMock()

    response = await _vector_op("backup", client)

    assert response["success"] is False
    assert "/api/knowledge-maintenance/backup" in response["error"]
    assert client.method_calls == []
