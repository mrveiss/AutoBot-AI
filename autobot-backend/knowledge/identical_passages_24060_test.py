# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Identical passages of several documents take one place in a search answer (#24060)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from advanced_rag_optimizer import RAGMetrics, RankedResult
from api.chat_citations import retrieve_citations
from api.knowledge_search import _execute_kb_search
from autobot_shared.partial_search import mark_degraded, was_degraded
from knowledge.identical_passages import ALSO_IN, one_place_per_text
from knowledge.ownership import KnowledgeOwnership
from knowledge.search_filters import filter_for_user_id
from services.rag_service import RAGService
from services.rag_visibility import one_place_ranked
from tools.tool_registry import ToolRegistry

SAME = "Restart the worker after changing the queue name."


def _hit(document: str, content: str = SAME, owner: str = "alice", **metadata) -> dict:
    about = {"owner_id": owner, "visibility": "private", "document_id": document, "title": f"Title {document}"}
    return {"content": content, "metadata": {**about, **metadata}, "score": 0.9, "node_id": f"{document}-{content}"}


def _kb(*hits: dict) -> SimpleNamespace:
    return SimpleNamespace(search=AsyncMock(return_value=list(hits)), ownership_manager=KnowledgeOwnership(None))


def _ranked(hit: dict) -> RankedResult:
    return RankedResult(hit["content"], hit["metadata"], 0.9, 0.0, 0.9, 1, "")


def _named(hit: dict) -> list:
    return [entry["id"] for entry in hit["metadata"].get(ALSO_IN, [])]


def test_two_copies_give_one_hit_that_names_the_other():
    first, second = _hit("a"), _hit("b")

    kept = one_place_per_text([first, second])

    assert len(kept) == 1
    assert kept[0]["metadata"][ALSO_IN] == [{"id": "b", "title": "Title b"}]
    assert ALSO_IN not in first["metadata"], "the hit given in is not changed"


def test_two_copies_from_one_document_name_nobody():
    kept = one_place_per_text([_hit("a"), _hit("a")])

    assert len(kept) == 1
    assert ALSO_IN not in kept[0]["metadata"]


def test_different_chunks_of_one_long_document_stay_separate():
    # the chunks may carry the fingerprint of the whole text: the key is each hit's own words
    chunks = [_hit("a", f"part {i}", content_fingerprint="whole") for i in range(3)]

    assert len(one_place_per_text(chunks)) == 3


def test_hits_without_text_are_never_merged():
    assert len(one_place_per_text([_hit("a", ""), _hit("b", "")])) == 2


def test_the_page_is_full_when_copies_are_folded():
    hits = [_hit("a"), _hit("b"), _hit("c", "second"), _hit("d", "third"), _hit("e", "fourth")]

    kept = one_place_per_text(hits, 3)

    assert [h["content"] for h in kept] == [SAME, "second", "third"]


def test_a_degraded_mark_on_a_folded_copy_survives():
    first, second = _hit("a"), _hit("b")
    mark_degraded([second])

    assert was_degraded(one_place_per_text([first, second]))
    assert was_degraded(one_place_ranked([_ranked(first), _ranked(second)], 5))


@pytest.mark.asyncio
async def test_a_list_of_entries_still_shows_every_copy():
    """The read filter serves lists too, so it folds nothing."""
    assert len(await filter_for_user_id([_hit("a"), _hit("b")], _kb(), "alice")) == 2


@pytest.mark.asyncio
async def test_the_search_page_folds_copies():
    kb = _kb(_hit("a"), _hit("b"))
    with patch("api.knowledge_search.get_vector_search_engine", AsyncMock(side_effect=RuntimeError("down"))):
        results = await _execute_kb_search(kb, "queue", 5, "hybrid", "alice", None, [], False)

    assert len(results) == 1 and _named(results[0]) == ["b"]


@pytest.mark.asyncio
async def test_a_reader_of_one_copy_learns_nothing_of_the_other():
    # the unreadable copy ranks first: folding before the read filter would keep it and drop hers
    kb = _kb(_hit("secret", owner="bob"), _hit("a"))

    result = await ToolRegistry(knowledge_base=kb).search_knowledge_base("queue", user_id="alice")

    assert SAME in result["result"]
    assert "secret" not in result["result"]
    assert "also in" not in result["result"]


@pytest.mark.asyncio
async def test_the_agents_tool_folds_copies_and_names_the_other():
    kb = _kb(_hit("a"), _hit("b"))

    result = await ToolRegistry(knowledge_base=kb).search_knowledge_base("queue", user_id="alice")

    assert result["result"].count(SAME) == 1
    assert "(also in: Title b)" in result["result"]


@pytest.mark.asyncio
async def test_the_chats_citations_fold_copies_and_name_the_other():
    message = SimpleNamespace(use_knowledge_base=True, content="queue")

    citations = await retrieve_citations(message, _kb(_hit("a"), _hit("b")), "alice", "s1")

    assert len(citations) == 1
    assert citations[0].also_in == [{"id": "b", "title": "Title b"}]


def test_the_rag_cut_folds_copies():
    """The chat's retrieval cuts here; its other exits call the same ``one_place_ranked``."""
    results = [_ranked(_hit("a")), _ranked(_hit("b")), _ranked(_hit("c", "second"))]

    kept = RAGService.__new__(RAGService)._apply_category_filter(results, RAGMetrics(), None, 2)

    assert [r.content for r in kept] == [SAME, "second"]
    assert [entry["id"] for entry in kept[0].metadata[ALSO_IN]] == ["b"]
    assert ALSO_IN not in results[0].metadata
