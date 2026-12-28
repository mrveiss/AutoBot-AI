# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Identical passages of several documents take one place in a search answer (#24060)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest

from advanced_rag_optimizer import RAGMetrics, RankedResult
from api.chat_citations import retrieve_citations
from api.chat_knowledge_manager import ChatKnowledgeManager
from api.knowledge_mcp import mcp_search_knowledge_base
from api.knowledge_search import _aistack_search, _execute_kb_search
from api.knowledge_search_aggregator import _search_facts, _search_relations
from api.knowledge_search_scoped import _build_scoped_search_response
from api.schemas_knowledge import SearchRequest
from async_chat_workflow import AsyncChatWorkflow
from autobot_shared.partial_search import mark_degraded, was_degraded
from knowledge._composed import KnowledgeBase
from knowledge.identical_passages import ALSO_IN, one_place_per_text
from knowledge.ownership import KnowledgeOwnership
from knowledge.schemas.mcp import KnowledgeSearchRequest
from knowledge.search_filters import SYSTEM_SCOPE, filter_for_user_id
from knowledge.write_scope import guard_caller_metadata
from services.knowledge.service import ChatKnowledgeService
from services.rag_service import RAGService
from services.rag_visibility import one_place_ranked
from tools.tool_registry import ToolRegistry

SAME = "Restart the worker after changing the queue name."


def _hit(document: str, content: str = SAME, owner: str = "alice", **metadata) -> dict:
    about = {"owner_id": owner, "visibility": "private", "document_id": document, "title": f"Title {document}"}
    about["fact_id"] = f"fact-{document}"
    return {"content": content, "metadata": {**about, **metadata}, "score": 0.9, "node_id": f"{document}-{content}"}


def _kb(*hits: dict) -> SimpleNamespace:
    return SimpleNamespace(search=AsyncMock(return_value=list(hits)), ownership_manager=KnowledgeOwnership(None))


def _ranked(hit: dict) -> RankedResult:
    return RankedResult(hit["content"], hit["metadata"], 0.9, 0.0, 0.9, 1, "")


def _named(hit: dict) -> list:
    return [entry["id"] for entry in hit["metadata"].get(ALSO_IN, [])]


def test_two_copies_give_one_hit_that_names_the_other_only_on_request():
    first, second = _hit("a"), _hit("b")

    [named] = one_place_per_text([first, second], name_copies=True)
    [unnamed] = one_place_per_text([first, second])

    assert named["metadata"][ALSO_IN] == [{"id": "b", "title": "Title b"}]
    assert ALSO_IN not in unnamed["metadata"]
    assert ALSO_IN not in first["metadata"], "the hit given in is not changed"


def test_two_copies_from_one_document_name_nobody():
    [kept] = one_place_per_text([_hit("a"), _hit("a")], name_copies=True)

    assert ALSO_IN not in kept["metadata"]


def test_a_fact_is_told_apart_by_its_id_before_its_file_path():
    hits = [_hit(d, document_id=None, file_path="notes.md") for d in ("a", "b")]

    [kept] = one_place_per_text(hits, name_copies=True)

    assert _named(kept) == ["fact-b"]


def test_texts_that_differ_in_indentation_stay_separate():
    assert len(one_place_per_text([_hit("a", "a:\n  b: 1"), _hit("b", "a:\nb: 1")])) == 2
    assert len(one_place_per_text([_hit("a", "a:  b \n\n"), _hit("b", "a: b")])) == 1


def test_different_chunks_and_hits_without_text_are_never_merged():
    chunks = [_hit("a", f"part {i}", content_fingerprint="whole") for i in range(3)]

    assert len(one_place_per_text(chunks)) == 3
    assert len(one_place_per_text([_hit("a", ""), _hit("b", "")])) == 2


@pytest.mark.parametrize("stored", ["private title", [{"id": "x", "title": "private title"}]])
def test_a_stored_also_in_is_neither_served_nor_written(stored):
    [kept] = one_place_per_text([_hit("a", also_in=stored)], name_copies=True)

    assert ALSO_IN not in kept["metadata"]
    assert guard_caller_metadata({ALSO_IN: stored, "title": "t"}) == {"title": "t"}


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
async def test_the_search_page_folds_copies_and_names_the_other():
    with patch("api.knowledge_search.get_vector_search_engine", AsyncMock(side_effect=RuntimeError("down"))):
        results = await _execute_kb_search(_kb(_hit("a"), _hit("b")), "queue", 5, "hybrid", "alice", None, [], False)

    assert len(results) == 1 and _named(results[0]) == ["b"]


@pytest.mark.asyncio
async def test_a_page_is_cut_after_the_read_filter_and_the_fold():
    hits = [_hit("secret", "hidden", owner="bob"), _hit("a"), _hit("b"), _hit("c", "two"), _hit("d", "three")]
    answer = {"results": hits, "clusters": [{"results": [_hit("e"), _hit("f", "four")]}], "total_count": 99}
    kb = SimpleNamespace(search=AsyncMock(return_value=answer), ownership_manager=KnowledgeOwnership(None))

    got = await _aistack_search(SearchRequest(query="q", limit=2, offset=1), kb, "alice", None, [], False)

    assert kb.search.await_args.kwargs["offset"] == 0 and kb.search.await_args.kwargs["limit"] == 6
    assert [hit["content"] for hit in got["results"]] == ["two", "three"]
    assert got["clusters"] == [], "the grouped copy is folded and the group's one other hit is on page one"
    assert got["total_count"] == got["total_results"] == 2


@pytest.mark.asyncio
async def test_the_scoped_search_names_only_readable_copies():
    hits = [_hit("secret", owner="bob"), _hit("a"), _hit("b")]
    request = SimpleNamespace(top_k=5, query="q", mode="hybrid")

    got = await _build_scoped_search_response(hits, request, "alice", None, [], KnowledgeOwnership(None))

    [kept] = got["results"]
    assert _named(kept) == ["b"]


@pytest.mark.asyncio
async def test_the_multi_source_search_keeps_the_relations_of_folded_copies():
    kb = _kb(_hit("a"), _hit("b"))
    kb.get_fact_relations = AsyncMock(return_value={"success": False})
    result = {"sources_searched": [], "related_facts": []}

    readable = await _search_facts(kb, "queue", 5, result, "alice", None, [], False)
    await _search_relations(kb, result, readable, "alice", None, [], False)

    [fact] = result["facts"]
    assert _named(fact) == ["b"]
    assert [c.args[0] for c in kb.get_fact_relations.await_args_list] == ["fact-a", "fact-b"]


@pytest.mark.asyncio
async def test_the_mcp_search_folds_copies_without_naming_them():
    with patch("api.knowledge_mcp._live_knowledge_base", AsyncMock(return_value=_kb(_hit("a"), _hit("b")))):
        got = await mcp_search_knowledge_base(KnowledgeSearchRequest(query="queue"), {"user_id": "alice"})

    assert len(got["results"]) == 1
    assert "Title b" not in str(got)


@pytest.mark.asyncio
async def test_the_agents_tool_folds_copies_and_keeps_names_out_of_the_conversation():
    # the unreadable copy ranks first: folding before the read filter would keep it and drop hers
    kb = _kb(_hit("secret", owner="bob"), _hit("a"), _hit("b"))

    result = (await ToolRegistry(knowledge_base=kb).search_knowledge_base("queue", user_id="alice"))["result"]

    assert result.count(SAME) == 1
    assert "secret" not in result and "Title b" not in result


@pytest.mark.asyncio
async def test_the_chats_sources_fold_copies_without_naming_them():
    kb = _kb(_hit("a"), _hit("b"))
    message = SimpleNamespace(use_knowledge_base=True, content="queue")

    [citation] = await retrieve_citations(message, kb, "alice", "s1")
    with patch("async_chat_workflow.get_knowledge_base_or_none", AsyncMock(return_value=kb)):
        _, results = await AsyncChatWorkflow.__new__(AsyncChatWorkflow)._execute_kb_search("queue", "alice")

    assert len(results) == 1
    assert "Title b" not in str(citation.model_dump()) + str(results)


def test_formatted_citations_carry_no_stored_names():
    fact = _ranked(_hit("a", also_in=[{"id": "x", "title": "private title"}]))

    assert "private title" not in str(ChatKnowledgeService.__new__(ChatKnowledgeService).format_citations([fact]))


@pytest.mark.asyncio
async def test_chat_knowledge_search_folds_within_the_chat_asked_for():
    manager = object.__new__(ChatKnowledgeManager)
    manager.knowledge_base = create_autospec(KnowledgeBase, instance=True)
    manager.knowledge_base.search.return_value = [_hit("a", source="chat_other"), _hit("b", source="chat_mine")]
    manager.knowledge_base.ownership_manager = KnowledgeOwnership(None)
    manager.chat_contexts = {}

    got = await manager.search_chat_knowledge("queue", chat_id="mine", include_temporary=False, user_id="alice")

    assert [result["metadata"]["document_id"] for result in got] == ["b"]


def _rag(hits: list) -> RAGService:
    service = RAGService.__new__(RAGService)
    ranked = [_ranked(hit) for hit in hits]
    service._mesh_retriever = MagicMock(
        retrieve=AsyncMock(return_value=MagicMock(ranked_chunks=MagicMock(return_value=ranked)))
    )
    service.kb_adapter = SimpleNamespace(search=AsyncMock(return_value=hits))
    service._emit_retrieval_feedback = service._store_feedback_in_stream = AsyncMock()
    service._ownership_manager = MagicMock(return_value=KnowledgeOwnership(None))
    return service


@pytest.mark.asyncio
async def test_every_retrieval_leg_folds_copies():
    hits = [_hit("a"), _hit("b"), _hit("c", "second")]
    service = _rag(hits)
    docs = SimpleNamespace(_initialized=True, search=AsyncMock(return_value=[_ranked(hits[1])]))

    mesh, _ = await service._run_mesh_retriever("queue", 2, SYSTEM_SCOPE)
    fallback, _ = await service._fallback_basic_search("queue", 2, principal=SYSTEM_SCOPE)
    with patch("services.knowledge.doc_indexer.get_doc_indexer_service", return_value=docs):
        merged = await service._merge_docs_leg("queue", [_ranked(hits[0])], None, 2, SYSTEM_SCOPE)
    cut = service._apply_category_filter([_ranked(hit) for hit in hits], RAGMetrics(), None, 2)

    for kept in (mesh, fallback, cut):
        assert [r.content for r in kept] == [SAME, "second"]
    assert [r.content for r in merged] == [SAME]
