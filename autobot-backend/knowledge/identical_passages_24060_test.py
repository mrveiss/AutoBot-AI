# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Identical passages of several documents take one place in a search answer (#24060)."""

import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest

import api.knowledge_search_documentation as documentation
from advanced_rag_optimizer import AdvancedRAGOptimizer, RAGMetrics, RankedResult
from api.chat import _enhance_with_knowledge_base
from api.chat_citations import retrieve_citations
from api.chat_knowledge_manager import ChatKnowledgeManager
from api.knowledge_graph_facts import visible_facts_page
from api.knowledge_mcp import (
    mcp_langchain_qa_chain,
    mcp_search_knowledge_base,
    mcp_summarize_knowledge_topic,
    mcp_vector_similarity_search,
)
from api.knowledge_search import _aistack_search, _execute_kb_search, _rag_search
from api.knowledge_search_aggregator import get_llm_context
from api.knowledge_search_aggregator import search as multi_source_search
from api.knowledge_search_scoped import _build_scoped_search_response
from api.schemas_knowledge import ContextRequest, SearchRequest
from async_chat_workflow import AsyncChatWorkflow
from autobot_shared.partial_search import mark_degraded, was_degraded
from knowledge._composed import KnowledgeBase
from knowledge.identical_passages import ALSO_IN, SEARCH_FETCH_CEILING, one_place_per_text
from knowledge.ownership import KnowledgeOwnership
from knowledge.schemas.mcp import KnowledgeSearchRequest
from knowledge.search_filters import SYSTEM_SCOPE, kb_principal
from knowledge.write_scope import guard_caller_metadata
from mcp_server.autobot_server import AutoBotMCPServer
from services.knowledge.service import ChatKnowledgeService
from services.rag_service import RAGService
from services.rag_visibility import filter_ranked, one_place_ranked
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


def test_texts_that_differ_in_indentation_or_inner_spacing_stay_separate():
    assert len(one_place_per_text([_hit("a", "a:\n  b: 1"), _hit("b", "a:\nb: 1")])) == 2
    assert len(one_place_per_text([_hit("a", 'label: "a  b"'), _hit("b", 'label: "a b"')])) == 2
    assert len(one_place_per_text([_hit("a", "\r\n\na: b  \r\n\n"), _hit("b", "a: b")])) == 1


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

    ranked = [_ranked(_hit("a")), _ranked(_hit("b"))]
    mark_degraded([ranked[1]])

    assert was_degraded(one_place_per_text([first, second]))
    assert was_degraded(one_place_ranked(ranked, 5))


@pytest.mark.asyncio
async def test_a_list_of_entries_still_shows_every_copy():
    """A listing reads through the same filter as a search, and folds nothing."""
    facts = [{**_hit(d), "fact_id": d, "timestamp": ""} for d in ("a", "b")]
    kb = SimpleNamespace(get_all_facts=AsyncMock(return_value=facts), ownership_manager=KnowledgeOwnership(None))

    page = await visible_facts_page(kb, None, 25, 0, "alice", None, [], False)

    assert len(page.facts) == 2


@pytest.mark.asyncio
async def test_the_search_page_folds_copies_and_names_the_other():
    with patch("api.knowledge_search.get_vector_search_engine", AsyncMock(side_effect=RuntimeError("down"))):
        results = await _execute_kb_search(_kb(_hit("a"), _hit("b")), "queue", 5, "hybrid", "alice", None, [], False)

    assert len(results) == 1 and _named(results[0]) == ["b"]


@pytest.mark.asyncio
async def test_the_kept_hit_takes_the_best_score_of_its_copies():
    low, high = _hit("a"), _hit("b")
    low["score"], high["score"] = 0.2, 0.9

    with patch("api.knowledge_search.get_vector_search_engine", AsyncMock(side_effect=RuntimeError("down"))):
        [kept] = await _execute_kb_search(_kb(low, high), "queue", 5, "hybrid", "alice", None, [], False)

    assert kept["metadata"]["document_id"] == "a" and kept["score"] == 0.9


@pytest.mark.asyncio
async def test_a_very_large_offset_asks_for_no_more_than_the_ceiling():
    kb = _kb()
    kb.search.side_effect = [[], {"results": [], "total_count": 0}]
    request = SearchRequest(query="queue", limit=10, offset=10**9)

    with (
        patch("api.knowledge_search._check_empty_kb_for_rag", AsyncMock(return_value=None)),
        patch("api.knowledge_search._reformulate_query_if_requested", AsyncMock(return_value=["queue"])),
    ):
        await _rag_search(request, kb, "alice", None, [], False)
    await _aistack_search(request, kb, "alice", None, [], False)

    asked = [call.kwargs.get("similarity_top_k") or call.kwargs.get("limit") for call in kb.search.await_args_list]
    assert asked == [SEARCH_FETCH_CEILING, SEARCH_FETCH_CEILING]


def _reformulated(*queries: str):
    return (
        patch("api.knowledge_search._check_empty_kb_for_rag", AsyncMock(return_value=None)),
        patch("api.knowledge_search._reformulate_query_if_requested", AsyncMock(return_value=list(queries))),
        patch("api.knowledge_search._process_with_rag_agent", AsyncMock(side_effect=lambda _q, hits, *_: hits)),
    )


@pytest.mark.parametrize("node_id", ["shared", None])
@pytest.mark.asyncio
async def test_an_unreadable_hit_does_not_take_a_readable_one_of_the_same_node(node_id):
    secret, mine = _hit("secret", owner="bob"), _hit("a")
    secret["node_id"] = mine["node_id"] = node_id
    empty_check, reformulate, agent = _reformulated("queue")

    with empty_check, reformulate, agent:
        got = await _rag_search(SearchRequest(query="queue"), _kb(secret, mine), "alice", None, [], False)

    assert [hit["metadata"]["document_id"] for hit in got] == ["a"]


@pytest.mark.asyncio
async def test_a_later_better_score_of_the_same_hit_passes_the_minimum():
    low, high = _hit("a"), _hit("a")
    low["score"], high["score"] = 0.2, 0.9
    kb = _kb()
    kb.search.side_effect = [[low], [high]]
    empty_check, reformulate, agent = _reformulated("q1", "q2")

    with empty_check, reformulate, agent:
        request = SearchRequest(query="queue", min_score=0.5, reformulate_query=True)
        got = await _rag_search(request, kb, "alice", None, [], False)

    assert [hit["score"] for hit in got] == [0.9]


@pytest.mark.asyncio
async def test_a_page_is_cut_after_the_read_filter_and_the_fold():
    hits = [_hit("secret", "hidden", owner="bob"), _hit("a"), _hit("b"), _hit("c", "two"), _hit("d", "three")]
    kb = _kb()
    kb.search.return_value = {"results": hits, "total_count": 99}

    got = await _aistack_search(SearchRequest(query="q", limit=2, offset=1), kb, "alice", None, [], False)

    assert kb.search.await_args.kwargs["offset"] == 0 and kb.search.await_args.kwargs["limit"] == 6
    assert [hit["content"] for hit in got["results"]] == ["two", "three"]
    assert got["total_count"] == got["total_results"] == 2


@pytest.mark.asyncio
async def test_a_grouped_answer_folds_across_groups_and_pages_each_group():
    group = {"results": [_hit("e"), _hit("f", "four"), _hit("g", "five")]}
    kb = _kb()
    kb.search.return_value = {"results": [_hit("a"), _hit("c", "two")], "clusters": [group], "total_count": 99}

    got = await _aistack_search(SearchRequest(query="q", limit=2, offset=1), kb, "alice", None, [], False)

    assert [hit["content"] for hit in got["results"]] == [SAME, "two"]
    assert [hit["content"] for hit in got["clusters"][0]["results"]] == ["five"]
    assert got["total_count"] == 3


@pytest.mark.asyncio
async def test_the_rag_search_pages_one_order():
    low, two, high = _hit("a"), _hit("c", "two"), _hit("b")
    low["score"], two["score"], high["score"] = 0.2, 0.8, 0.9
    kb = _kb()
    kb.search.side_effect = [[low, two], [high]]
    request = SearchRequest(query="queue", limit=1, offset=1, min_score=0.5, reformulate_query=True)
    agent = AsyncMock(side_effect=lambda _query, hits, *_: hits)

    with (
        patch("api.knowledge_search._check_empty_kb_for_rag", AsyncMock(return_value=None)),
        patch("api.knowledge_search._reformulate_query_if_requested", AsyncMock(return_value=["q1", "q2"])),
        patch("api.knowledge_search._process_with_rag_agent", agent),
    ):
        got = await _rag_search(request, kb, "alice", None, [], False)

    assert [hit["content"] for hit in got] == ["two"]


@pytest.mark.asyncio
async def test_the_scoped_search_names_only_readable_copies():
    hits = [_hit("secret", owner="bob"), _hit("a"), _hit("b")]
    request = SimpleNamespace(top_k=5, query="q", mode="hybrid")

    got = await _build_scoped_search_response(hits, request, "alice", None, [], KnowledgeOwnership(None))

    [kept] = got["results"]
    assert _named(kept) == ["b"]


@pytest.mark.asyncio
async def test_the_multi_source_search_folds_facts_and_documents_together():
    kb = _kb(_hit("a"), _hit("b"))
    kb.get_fact_relations = AsyncMock(return_value={"success": False})
    threads = []

    def documents(**_kwargs):
        threads.append(threading.current_thread())
        return [{"content": SAME, "metadata": {"file_path": "guide.md"}}]

    searcher = SimpleNamespace(search=documents)
    with (
        patch("api.knowledge_search_aggregator.get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch("api.knowledge_search_aggregator.get_documentation_searcher", return_value=searcher),
    ):
        request = SearchRequest(query="queue", doc_results=5)
        got = await multi_source_search(MagicMock(), request, {"user_id": "alice", "role": "user"})

    [fact] = got["facts"]
    assert _named(fact) == ["b", "guide.md"]
    assert got["documentation"] == [] and got["total_results"] == 1
    assert [c.args[0] for c in kb.get_fact_relations.await_args_list] == ["fact-a", "fact-b"]
    assert threads and threads[0] is not threading.main_thread()


@pytest.mark.asyncio
async def test_a_related_fact_with_a_found_facts_text_takes_no_second_place():
    kb = _kb(_hit("a"))
    same = {"content": SAME, "metadata": {"owner_id": "alice", "visibility": "private"}}
    relation = {"to": "t", "from": "fact-a", "type": "relates_to", "direction": "outgoing", "target_fact": same}
    kb.get_fact_relations = AsyncMock(return_value={"success": True, "relations": [relation]})

    with patch("api.knowledge_search_aggregator.get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        request = SearchRequest(query="queue", include_sources=["facts", "relations"])
        got = await multi_source_search(MagicMock(), request, {"user_id": "alice", "role": "user"})

    assert len(got["facts"]) == 1 and got["related_facts"] == []


@pytest.mark.asyncio
async def test_the_context_adds_no_document_text_a_fact_already_holds():
    kb = _kb(_hit("a"))
    threads = []

    def documents(**_kwargs):
        threads.append(threading.current_thread())
        return [{"content": text, "metadata": {"source": "guide"}} for text in (SAME, "other page")]

    searcher = SimpleNamespace(search=documents, is_documentation_query=lambda _query: True)
    with (
        patch("api.knowledge_search_aggregator.get_or_create_knowledge_base", AsyncMock(return_value=kb)),
        patch("api.knowledge_search_documentation.get_documentation_searcher", return_value=searcher),
    ):
        request = ContextRequest(query="queue", include_relations=False)
        got = await get_llm_context(MagicMock(), request, {"user_id": "alice", "role": "user"})

    assert got["context"].count(SAME) == 1 and "other page" in got["context"]
    assert threads and threads[0] is not threading.main_thread()


@pytest.mark.asyncio
async def test_the_context_holds_a_text_and_a_shared_relation_once():
    kb = _kb(_hit("a"), _hit("b"))
    target = {"content": "TARGET", "metadata": {"owner_id": "alice", "visibility": "private"}}
    relation = {"to": "t", "type": "relates_to", "target_fact": target}
    kb.get_fact_relations = AsyncMock(return_value={"success": True, "relations": [relation]})

    with patch("api.knowledge_search_aggregator.get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        request = ContextRequest(query="queue", include_documentation=False)
        got = await get_llm_context(MagicMock(), request, {"user_id": "alice", "role": "user"})

    assert got["context"].count(SAME) == 1 and got["context"].count("TARGET") == 1
    assert kb.get_fact_relations.await_count == 2


def test_the_documentation_searcher_is_published_only_when_ready():
    published = []

    def initialize():
        published.append(documentation._documentation_searcher)
        return True

    searcher = SimpleNamespace(initialize=initialize)
    with (
        patch.object(documentation, "_documentation_searcher", None),
        patch("services.chat_knowledge_service.DocumentationSearcher", return_value=searcher),
    ):
        assert documentation.get_documentation_searcher() is searcher

    assert published == [None]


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
    hits = [_hit("c", source="chat_other"), _hit("a", source="chat_mine"), _hit("b", source="chat_mine")]
    manager.knowledge_base.search.return_value = hits
    manager.knowledge_base.ownership_manager = KnowledgeOwnership(None)
    manager.chat_contexts = {"mine": SimpleNamespace(chat_id="mine", temporary_knowledge=[{"content": SAME}])}

    got = await manager.search_chat_knowledge(SAME, chat_id="mine", user_id="alice")

    assert [result["metadata"]["document_id"] for result in got] == ["a"]


@pytest.mark.asyncio
async def test_the_other_chat_and_agent_reads_fold_copies():
    message = SimpleNamespace(use_knowledge_base=True, content="queue")

    _, sources = await _enhance_with_knowledge_base(message, _kb(_hit("a"), _hit("b")), "alice")
    got = await ToolRegistry(knowledge_base=_kb(_hit("a"), _hit("b"))).get_fact(query="queue", user_id="alice")

    assert len(sources) == 1
    assert got["result"].count(SAME) == 1


@pytest.mark.asyncio
async def test_the_mcp_vector_search_and_summary_fold_copies():
    user = {"user_id": "alice"}
    kb = _kb(_hit("a"), _hit("b"))
    kb.vector_store = True

    with patch("api.knowledge_mcp._live_knowledge_base", AsyncMock(return_value=kb)):
        found = await mcp_vector_similarity_search({"query": "queue"}, user)
        summary = await mcp_summarize_knowledge_topic({"topic": "queue"}, user)

    assert len(found["results"]) == 1
    assert summary["summary"].count(SAME) == 1 and summary["source_count"] == 1


@pytest.mark.asyncio
async def test_the_mcp_question_answering_folds_copies():
    kb = _kb(_hit("a"), _hit("b"))

    with (
        patch("api.knowledge_mcp._live_knowledge_base", AsyncMock(return_value=kb)),
        patch("api.knowledge_mcp._get_chat_ollama", return_value=None),
    ):
        got = await mcp_langchain_qa_chain({"question": "queue"}, {"user_id": "alice"})

    assert got["success"] and len(got["sources"]) == 1


@pytest.mark.asyncio
async def test_the_stdio_search_folds_copies():
    kb = _kb(_hit("a", visibility="system"), _hit("b", visibility="system"))

    with patch("knowledge._composed.get_knowledge_base", AsyncMock(return_value=kb)):
        got = await AutoBotMCPServer._kb_search(None, "queue", limit=5)

    assert got["count"] == 1


def _optimizer() -> AdvancedRAGOptimizer:
    optimizer = AdvancedRAGOptimizer.__new__(AdvancedRAGOptimizer)
    optimizer.diversity_threshold = 0.5
    optimizer.hybrid_weight_semantic = optimizer.hybrid_weight_keyword = 0.5
    return optimizer


def test_only_a_facts_own_near_duplicate_is_dropped_before_the_read_filter():
    two_facts = [_ranked(_hit("a")), _ranked(_hit("b"))]
    one_fact = [_ranked(_hit("a")), _ranked(_hit("a"))]

    assert len(_optimizer()._diversify_results(two_facts)) == 2
    assert len(_optimizer()._diversify_results(one_fact)) == 1


def test_hybrid_merging_joins_one_passage_of_one_fact_only():
    twice = _optimizer()._combine_hybrid_results([_ranked(_hit("a"))], [_ranked(_hit("a"))])
    apart = _optimizer()._combine_hybrid_results([_ranked(_hit("a"))], [_ranked(_hit("b"))])

    assert len(twice) == 1 and len(apart) == 2


@pytest.mark.asyncio
async def test_an_unreadable_semantic_hit_does_not_take_a_readable_keyword_hit():
    private = RankedResult(SAME, {"fact_id": "p", "owner_id": "bob", "visibility": "private"}, 0.9, 0.0, 0.9, 1, "")
    readable = RankedResult(SAME, {"owner_id": "alice", "visibility": "private"}, 0.0, 0.7, 0.0, 1, "")

    combined = _optimizer()._combine_hybrid_results([private], [readable])
    kept = await filter_ranked(combined, kb_principal({"user_id": "alice"}), KnowledgeOwnership(None))

    assert [result.metadata["owner_id"] for result in kept] == ["alice"]


def test_two_passages_of_one_fact_with_the_same_opening_stay_two():
    about, opening = {"fact_id": "f"}, "x" * 100
    first = RankedResult(opening + " first", about, 0.9, 0.0, 0.9, 1, "")
    second = RankedResult(opening + " second", about, 0.8, 0.0, 0.8, 2, "")

    assert len(_optimizer()._combine_hybrid_results([first, second], [])) == 2


def test_a_passage_found_twice_keeps_its_best_score():
    best = RankedResult(SAME, {"fact_id": "f"}, 0.9, 0.0, 0.0, 1, "")
    worse = RankedResult(SAME, {"fact_id": "f"}, 0.2, 0.0, 0.0, 2, "")

    [kept] = _optimizer()._combine_hybrid_results([best, worse], [])

    assert kept.semantic_score == 0.9


def test_a_hit_without_a_fact_id_is_joined_only_to_one_with_the_same_metadata():
    bare = [RankedResult(SAME, {}, 0.9, 0.0, 0.0, 1, ""), RankedResult(SAME, {}, 0.0, 0.7, 0.0, 1, "")]

    assert len(_optimizer()._combine_hybrid_results(bare[:1], bare[1:])) == 1


@pytest.mark.asyncio
async def test_a_renamed_documents_passage_is_still_found():
    old = _ranked(_hit("old", file_path="old.md", visibility="system"))
    new = _ranked(_hit("new", file_path="new.md", visibility="system"))
    service = RAGService.__new__(RAGService)
    service.config = SimpleNamespace(enable_reranking=False, enable_rlm_refinement=False)
    service.optimizer = SimpleNamespace(advanced_search=AsyncMock(return_value=([old, new], RAGMetrics())))
    service._ownership_manager = MagicMock(return_value=KnowledgeOwnership(None))
    service._filter_stale_chunks = AsyncMock(
        side_effect=lambda found: [hit for hit in found if hit.metadata["file_path"] != "old.md"]
    )

    results, _ = await service._execute_and_cache_search("queue", 5, False, 30.0, None, "", SYSTEM_SCOPE)

    assert [result.metadata["file_path"] for result in results] == ["new.md"]


@pytest.mark.asyncio
async def test_search_visible_folds_after_the_read_filter():
    hits = [_hit("secret", owner="bob"), _hit("a"), _hit("b"), _hit("c", "second")]
    optimizer = _optimizer()
    optimizer.kb = SimpleNamespace(ownership_manager=KnowledgeOwnership(None))
    optimizer.advanced_search = AsyncMock(return_value=([_ranked(hit) for hit in hits], RAGMetrics()))

    kept, _ = await optimizer.search_visible("queue", 2, kb_principal({"user_id": "alice"}))

    assert [result.content for result in kept] == [SAME, "second"]
    assert kept[0].metadata["document_id"] == "a"


def test_a_ranked_result_is_served_without_stored_names():
    [kept] = one_place_ranked([_ranked(_hit("a", also_in=[{"id": "x", "title": "private title"}]))], 5)

    assert ALSO_IN not in kept.metadata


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
    readable = {"visibility": "system"}  # the legs are asked without a user, who reads no private entry
    hits = [_hit("a", **readable), _hit("b", **readable), _hit("c", "second", **readable)]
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
