# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The graph relations of a multi-source answer: what may be read, once, and only for the page (#24060)."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.knowledge_search_aggregator import get_llm_context
from api.knowledge_search_aggregator import search as multi_source_search
from api.schemas_knowledge import ContextRequest, SearchRequest
from knowledge.ownership import KnowledgeOwnership

SAME = "Restart the worker after changing the queue name."


def _hit(document: str, content: str = SAME) -> dict:
    about = {"owner_id": "alice", "visibility": "private", "document_id": document, "fact_id": f"fact-{document}"}
    return {"content": content, "metadata": about, "score": 0.9, "node_id": document}


def _kb(*hits: dict) -> SimpleNamespace:
    return SimpleNamespace(search=AsyncMock(return_value=list(hits)), ownership_manager=KnowledgeOwnership(None))


def _related(to: str, content: str, kind: str = "relates_to", **metadata) -> dict:
    about = {"owner_id": "alice", "visibility": "private", **metadata}
    fact = {"content": content, "metadata": json.dumps(about)}
    return {"to": to, "from": "fact-a", "type": kind, "direction": "outgoing", "target_fact": fact}


async def _ask(route, request, kb) -> dict:
    with patch("api.knowledge_search_aggregator.get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        return await route(MagicMock(), request, {"user_id": "alice", "role": "user"})


def _relations_kb(*relations: dict) -> SimpleNamespace:
    kb = _kb(_hit("a"))
    kb.get_fact_relations = AsyncMock(return_value={"success": True, "relations": list(relations)})
    return kb


@pytest.mark.asyncio
async def test_a_rejected_related_fact_enters_neither_the_answer_nor_the_context():
    rejected = _related("t", "REJECTED CLAIM", verification_status="rejected")

    found = await _ask(
        multi_source_search,
        SearchRequest(query="queue", include_sources=["facts", "relations"]),
        _relations_kb(rejected),
    )
    context = await _ask(
        get_llm_context, ContextRequest(query="queue", include_documentation=False), _relations_kb(rejected)
    )

    assert found["related_facts"] == []
    assert "REJECTED CLAIM" not in context["context"]


@pytest.mark.asyncio
async def test_a_related_facts_stored_names_are_not_served():
    stored = _related("t", "TARGET", also_in=[{"id": "x", "title": "private title"}])
    request = SearchRequest(query="queue", include_sources=["facts", "relations"])

    got = await _ask(multi_source_search, request, _relations_kb(stored))

    [related] = got["related_facts"]
    assert "private title" not in str(got)
    assert json.loads(related["metadata"])["owner_id"] == "alice"


@pytest.mark.asyncio
async def test_unreadable_targets_do_not_push_a_readable_one_out_of_the_context():
    hidden = [_related(to, "HIDDEN", owner_id="bob") for to in ("h1", "h2")]
    kb = _relations_kb(*hidden, _related("t", "TARGET"))

    got = await _ask(get_llm_context, ContextRequest(query="queue", include_documentation=False), kb)

    assert "TARGET" in got["context"] and "HIDDEN" not in got["context"]


@pytest.mark.asyncio
async def test_two_relations_to_one_target_add_it_once():
    kb = _relations_kb(_related("t", "TARGET"), _related("t", "TARGET", kind="supports"))

    got = await _ask(get_llm_context, ContextRequest(query="queue", include_documentation=False), kb)

    assert got["context"].count("TARGET") == 1


@pytest.mark.asyncio
async def test_only_facts_of_the_page_are_expanded():
    kb = _kb(_hit("a"), _hit("c", "second"))
    kb.get_fact_relations = AsyncMock(return_value={"success": False})

    await _ask(multi_source_search, SearchRequest(query="queue", limit=1, include_sources=["facts", "relations"]), kb)

    assert [call.args[0] for call in kb.get_fact_relations.await_args_list] == ["fact-a"]
