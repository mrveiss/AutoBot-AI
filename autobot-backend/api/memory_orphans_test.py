# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The orphan clean-up refuses when it cannot tell which chats exist, and deletes by exact id (#13840)."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from api import memory, memory_orphans
from autobot_memory_graph import UNSCOPED_ALL_USERS, AutoBotMemoryGraph
from chat_history.session_listing import SessionListingMixin


def _entity(entity_id: str, session_id: str, name: str = "same name", **metadata) -> dict:
    return {"id": entity_id, "name": name, "metadata": {"session_id": session_id, **metadata}}


def _request(monkeypatch, chat_ids=(), error: Exception | None = None) -> MagicMock:
    manager = SimpleNamespace(
        list_session_ids=AsyncMock(return_value=[{"chatId": c} for c in chat_ids], side_effect=error),
        list_terminal_log_ids=AsyncMock(return_value=set()),
    )
    monkeypatch.setattr("utils.chat_utils.get_chat_history_manager", lambda request: manager)
    return MagicMock()


def _graph(entities) -> AutoBotMemoryGraph:
    graph = AutoBotMemoryGraph()
    graph._initialized = True
    graph.search_entities = AsyncMock(return_value=entities)
    graph.delete_entity_with_id = AsyncMock(return_value=True)
    return graph


async def _clean_up(graph, request, dry_run: bool = False) -> dict:
    response = await memory.cleanup_orphaned_conversation_entities(
        admin_check=True, request=request, dry_run=dry_run, memory_graph=graph
    )
    return json.loads(response.body)["data"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error, status", [(OSError("unreadable"), 500), (None, 409)])
async def test_cleanup_refuses_a_failed_or_empty_listing(monkeypatch, error, status) -> None:
    graph = _graph([_entity("e-1", "gone")])

    with pytest.raises(HTTPException) as refused:
        await _clean_up(graph, _request(monkeypatch, error=error))

    assert refused.value.status_code == status
    graph.delete_entity_with_id.assert_not_awaited()


@pytest.mark.asyncio
async def test_cleanup_deletes_by_id_and_keeps_migrated_entries(monkeypatch) -> None:
    graph = _graph([_entity("live", "here"), _entity("orphan", "gone"), _entity("moved", "gone", migrated_from="old")])

    data = await _clean_up(graph, _request(monkeypatch, chat_ids=["here"]))

    assert data["deleted_count"] == 1
    graph.delete_entity_with_id.assert_awaited_once_with("orphan", cascade_relations=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stored, cut", [(1, False), (2, True)])
async def test_cleanup_says_cut_only_when_entries_were_left_out(monkeypatch, stored, cut) -> None:
    monkeypatch.setattr(memory_orphans, "ORPHAN_SCAN_LIMIT", 1)
    graph = _graph([_entity(f"e-{n}", "gone") for n in range(stored)])

    data = await _clean_up(graph, _request(monkeypatch, chat_ids=["here"]), dry_run=True)

    assert (data["truncated"], data["orphaned_count"]) == (cut, 1)
    assert graph.search_entities.await_args.kwargs["limit"] == 2


@pytest.mark.asyncio
async def test_delete_by_id_removes_only_that_entity_of_two_with_one_name(monkeypatch) -> None:
    graph = AutoBotMemoryGraph()
    graph._initialized = True
    graph.redis_client = AsyncMock()
    graph.redis_client.delete.return_value = 1
    graph.get_entity = AsyncMock(return_value=_entity("second", "gone"))
    monkeypatch.setattr("autobot_memory_graph.entity_upsert.release_name", AsyncMock())

    assert await graph.delete_entity_with_id("second") is True

    assert graph.get_entity.await_args.kwargs["entity_id"] == "second"
    assert "memory:entity:second" in [call.args[0] for call in graph.redis_client.delete.await_args_list]


@pytest.fixture
def stray_terminal_log(tmp_path) -> Path:
    """A chats folder that holds one terminal log and no chat."""
    (tmp_path / "abc_terminal.log").write_text("", encoding="utf-8")
    return tmp_path


@pytest.mark.asyncio
async def test_terminal_log_ids_are_read_without_creating_chats(stray_terminal_log) -> None:
    listing = SessionListingMixin.__new__(SessionListingMixin)
    listing._get_chats_directory = lambda: str(stray_terminal_log)

    assert await listing.list_terminal_log_ids() == {"abc"}
    assert [p.name for p in stray_terminal_log.iterdir()] == ["abc_terminal.log"]


@pytest.mark.asyncio
async def test_cleanup_refuses_when_the_entries_cannot_be_read(monkeypatch) -> None:
    graph = AutoBotMemoryGraph()
    graph._initialized = True
    graph.redis_client = MagicMock()
    graph.redis_client.execute_command = AsyncMock(side_effect=OSError("index"))
    graph.redis_client.scan_iter.side_effect = OSError("scan")

    with pytest.raises(HTTPException) as refused:
        await _clean_up(graph, _request(monkeypatch, chat_ids=["here"]))

    assert refused.value.status_code == 500
    assert await graph.search_entities(query="*", owner=UNSCOPED_ALL_USERS) == []
