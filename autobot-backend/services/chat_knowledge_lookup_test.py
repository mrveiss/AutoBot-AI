# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat turn no model answers shows the knowledge passages that match it (#24536).

The model pass, the failover, the retrieval service, its content firewall, the reader filter and the writer of the
chat history are real. The provider's HTTP connection, the search back end and the store's file are stand-ins.
"""

import asyncio
import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from advanced_rag_optimizer import RAGMetrics
from autobot_shared.ai_lines import VERIFIED_USER_KEY
from autobot_shared.embedding_model import SEARCH_FAILED_NOTE, SearchFailedError
from chat_history.message_schema import KNOWLEDGE_LOOKUP_TYPE, as_llm_messages, message_type
from chat_history.turn_projection import project_turn_pairs
from chat_workflow.answer_sources import attach_answer_proof
from chat_workflow.knowledge_lookup import FOUND_TEXT, NOTHING_FOUND_TEXT, PARTIAL_TEXT
from chat_workflow.llm_failover_19753_test import _ctx, _registry, _texts, _world
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.provider_switch_graph_23730_test import _manager as _graph_manager
from chat_workflow.provider_switch_graph_23730_test import _switched, http  # noqa: F401 -- fixture by name
from chat_workflow.streamed_reply_persistence_test import _InMemoryChatHistory
from context_window_manager import ContextWindowManager
from knowledge.search_filters import SYSTEM_SCOPE
from services.chat_knowledge_quarantine_turn_test import (  # noqa: F401  (_default_policy is an autouse fixture)
    MARK,
    MARKED,
    POISON,
    QUESTION,
    _default_policy,
)
from services.chat_knowledge_service import ChatKnowledgeService
from services.knowledge.rag_firewall import QUARANTINE_MESSAGE
from services.llm_default_route import ProviderTurnRefused
from services.memory.compression import ContextCompressionService
from services.rag_service_visibility_16664_test import harness  # noqa: F401 -- fixture by name
from testkit.fake_http_client import FakeHttpClient, FakeReply, FakeStreamBody, ollama_chunk

KEPT = [
    {"id": "fact1", "content": "Redis listens on its default port.", "score": 0.92, "source": "docs/redis.md"},
    {"id": "fact2", "content": "The port is set in redis.conf.", "score": 0.81, "source": "docs/network.md"},
]
#: A turn that answered without looking in the knowledge base.
NOT_SEARCHED = {"lightweight_mode_used": True}


@pytest.fixture
def history(monkeypatch):
    """The chat-history store the turn is written to."""
    instance = _InMemoryChatHistory()
    monkeypatch.setattr("chat_history.ChatHistoryManager", lambda: instance)
    return instance


def _finds(rag, template, *texts):
    """Make the search *rag* return *texts*, best first."""
    results = [
        dataclasses.replace(template, content=text, metadata={"id": f"f{n}"}, rerank_score=0.9 - n / 100)
        for n, text in enumerate(texts)
    ]
    rag.advanced_search.return_value = (results, RAGMetrics())


def _no_backup():
    """A provider registry in which no other model answers either."""
    registry = _registry()
    registry.get_provider_for_request = AsyncMock(side_effect=RuntimeError("no provider"))
    return registry


def _manager(rag, docs=None):
    """A manager over the real retrieval service; *docs* is its documentation search."""
    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    manager.knowledge_service = ChatKnowledgeService(rag, enable_doc_search=False)
    manager.knowledge_service.doc_searcher = docs
    return manager


async def _turn(http_client, rag, *, docs=None, hand_picked=False, iteration=1, **ctx_fields):
    """The items of one model pass of a turn that asks QUESTION."""
    manager = _manager(rag, docs)
    metadata = {"model_override": "primary-model"} if hand_picked else {}
    session = SimpleNamespace(metadata=metadata, conversation_history=[])
    manager.get_or_create_session = AsyncMock(return_value=session)
    ctx = _ctx(**{"message": QUESTION, **ctx_fields})
    with _world(_no_backup()):
        return [i async for i in manager._collect_llm_iteration_response(http_client, "hello", iteration, ctx)]


def _lookup(items):
    """The turn's one message, which is a lookup; no model text follows it."""
    message, end = items
    assert message.type == message.metadata["message_type"] == KNOWLEDGE_LOOKUP_TYPE
    assert end == (None, None)
    return message


# --- no model, or a model that fails -------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error"),
    [
        pytest.param(404, None, id="no-such-model"),
        pytest.param(503, None, id="provider-down"),
        pytest.param(None, aiohttp.ClientConnectionError("refused"), id="nothing-listens"),
        pytest.param(None, asyncio.TimeoutError(), id="no-answer-in-time"),
    ],
)
@pytest.mark.parametrize("hand_picked", [False, True], ids=["default-model", "hand-picked-model"])
async def test_without_a_model_the_turn_shows_the_passages_it_already_found(
    mock_rag_service, status, error, hand_picked
):
    http_client = FakeHttpClient(FakeReply(status) if status else None, error)

    message = _lookup(await _turn(http_client, mock_rag_service, hand_picked=hand_picked, rag_citations=KEPT))

    assert message.content.split("\n\n") == [
        FOUND_TEXT,
        "**1. docs/redis.md**",
        KEPT[0]["content"],
        "**2. docs/network.md**",
        KEPT[1]["content"],
    ]
    sources = message.metadata["citations"]
    assert [(s["type"], s["id"], s["source"]) for s in sources] == [
        ("knowledge_base", "fact1", "docs/redis.md"),
        ("knowledge_base", "fact2", "docs/network.md"),
    ]
    mock_rag_service.advanced_search.assert_not_awaited()  # the turn's own search is used, never a second one


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ctx_fields",
    [
        pytest.param({"context": NOT_SEARCHED}, id="lightweight-turn"),
        pytest.param({"message": "hello redis"}, id="a-greeting-is-not-searched"),
        pytest.param({"initial_prompt": f"{SEARCH_FAILED_NOTE}\n{QUESTION}"}, id="the-turn-s-search-failed"),
        pytest.param({}, id="nothing-kept"),
    ],
)
async def test_a_turn_that_kept_no_passage_searches_once(mock_rag_service, sample_search_results, ctx_fields):
    _finds(mock_rag_service, sample_search_results[0], "Redis listens on its default port.")

    message = _lookup(await _turn(FakeHttpClient(FakeReply(404)), mock_rag_service, **ctx_fields))

    assert "Redis listens on its default port." in message.content
    assert [s["id"] for s in message.metadata["citations"]] == ["f0"]
    mock_rag_service.advanced_search.assert_awaited_once()


@pytest.mark.asyncio
async def test_passages_the_prompt_budget_cut_are_still_shown(mock_rag_service, sample_search_results):
    _finds(mock_rag_service, sample_search_results[0], "Redis listens on its default port.")
    manager = _manager(mock_rag_service)
    session = SimpleNamespace(metadata={}, conversation_history=[])
    over = patch.object(ContextWindowManager, "async_should_compress", AsyncMock(return_value=True))
    none_fit = patch.object(ContextCompressionService, "compress_kb_results", AsyncMock(return_value=[]))

    with over, none_fit:
        kept = await manager._retrieve_prompt_knowledge(session, QUESTION, "primary-model", True, False, SYSTEM_SCOPE)
        items = await _turn(FakeHttpClient(FakeReply(404)), mock_rag_service, rag_citations=kept[1])

    assert kept == ("", [])
    assert "Redis listens on its default port." in _lookup(items).content


@pytest.mark.asyncio
async def test_a_search_that_finds_nothing_says_so(mock_rag_service, sample_search_results):
    _finds(mock_rag_service, sample_search_results[0])

    message = _lookup(await _turn(FakeHttpClient(FakeReply(404)), mock_rag_service))

    assert message.content == NOTHING_FOUND_TEXT
    assert message.metadata["citations"] == []
    mock_rag_service.advanced_search.assert_awaited_once()


# --- a search that failed is never "nothing found" -----------------------------------------------


def _broken_docs():
    """A documentation search that cannot run."""
    search = MagicMock(side_effect=RuntimeError("index unreadable"))
    return SimpleNamespace(is_documentation_query=lambda _query: True, search=search)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [SearchFailedError, RuntimeError, asyncio.TimeoutError])
async def test_a_failed_search_leaves_the_model_s_error(mock_rag_service, failure):
    mock_rag_service.advanced_search.side_effect = failure("store down")

    items = await _turn(FakeHttpClient(FakeReply(503)), mock_rag_service)

    assert _texts(items) == ["LLM service error: 503"]


@pytest.mark.asyncio
async def test_a_failed_documentation_search_with_no_other_passage_leaves_the_model_s_error(
    mock_rag_service, sample_search_results
):
    _finds(mock_rag_service, sample_search_results[0])

    items = await _turn(FakeHttpClient(FakeReply(503)), mock_rag_service, docs=_broken_docs())

    assert _texts(items) == ["LLM service error: 503"]


@pytest.mark.asyncio
async def test_a_failed_documentation_search_keeps_the_passages_of_the_other_one(
    mock_rag_service, sample_search_results
):
    _finds(mock_rag_service, sample_search_results[0], "Redis listens on its default port.")

    items = await _turn(FakeHttpClient(FakeReply(503)), mock_rag_service, docs=_broken_docs())

    message = _lookup(items)
    assert "Redis listens on its default port." in message.content
    assert message.content.split("\n\n")[:2] == [FOUND_TEXT, PARTIAL_TEXT]
    assert message.metadata["degraded"] is True


@pytest.mark.asyncio
async def test_passages_the_turn_kept_from_a_partial_search_say_so(mock_rag_service, sample_search_results):
    _finds(mock_rag_service, sample_search_results[0], "Redis listens on its default port.")
    service = _manager(mock_rag_service, _broken_docs()).knowledge_service
    _, kept, _, _ = await service.conversation_aware_retrieve(
        query=QUESTION, conversation_history=[], force_retrieval=True, principal=SYSTEM_SCOPE
    )

    message = _lookup(await _turn(FakeHttpClient(FakeReply(503)), mock_rag_service, rag_citations=kept))

    assert message.content.split("\n\n")[1] == PARTIAL_TEXT
    assert message.metadata["degraded"] is True


@pytest.mark.asyncio
async def test_passages_of_a_complete_search_say_nothing_about_a_failure(mock_rag_service):
    message = _lookup(await _turn(FakeHttpClient(FakeReply(503)), mock_rag_service, rag_citations=KEPT))

    assert PARTIAL_TEXT not in message.content
    assert "degraded" not in message.metadata


@pytest.mark.asyncio
async def test_a_failed_firewall_inspection_leaves_the_model_s_error(mock_rag_service, sample_search_results):
    _finds(mock_rag_service, sample_search_results[0], "Redis listens on its default port.")

    with patch("services.knowledge.rag_firewall.inspect_rag_context", AsyncMock(side_effect=RuntimeError("down"))):
        items = await _turn(FakeHttpClient(FakeReply(503)), mock_rag_service)

    assert _texts(items) == ["LLM service error: 503"]


@pytest.mark.asyncio
async def test_a_normal_turn_tells_the_model_that_the_search_failed(mock_rag_service):
    mock_rag_service.advanced_search.side_effect = RuntimeError("store down")
    session = SimpleNamespace(metadata={}, conversation_history=[])

    found = await _manager(mock_rag_service)._retrieve_prompt_knowledge(
        session, QUESTION, "primary-model", True, False, SYSTEM_SCOPE
    )

    assert found == (SEARCH_FAILED_NOTE, [])


# --- the reader's view and the content firewall --------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reader", "own", "hidden"),
    [("A", "a-own", "b-private"), ("B", "b-private", "a-own"), (None, "system-fact", "a-own")],
    ids=["A", "B", "no-user"],
)
async def test_a_reader_gets_only_the_passages_they_may_read(request, reader, own, hidden):
    rag = request.getfixturevalue("harness").svc
    context = {**NOT_SEARCHED, **({VERIFIED_USER_KEY: reader} if reader else {})}

    message = _lookup(await _turn(FakeHttpClient(FakeReply(404)), rag, context=context))

    assert own in [s["content"] for s in message.metadata["citations"]]
    assert hidden not in [s["content"] for s in message.metadata["citations"]]
    assert hidden not in message.content


@pytest.mark.asyncio
async def test_a_quarantined_passage_is_shown_as_withheld(mock_rag_service, sample_search_results):
    _finds(mock_rag_service, sample_search_results[0], MARKED)

    message = _lookup(await _turn(FakeHttpClient(FakeReply(404)), mock_rag_service, context=NOT_SEARCHED))

    assert QUARANTINE_MESSAGE in message.content
    assert MARK not in message.content and "quarterly" not in message.content


@pytest.mark.asyncio
async def test_a_passage_the_firewall_blocks_is_not_shown(mock_rag_service, sample_search_results):
    _finds(mock_rag_service, sample_search_results[0], POISON)

    message = _lookup(await _turn(FakeHttpClient(FakeReply(404)), mock_rag_service, context=NOT_SEARCHED))

    assert message.content == NOTHING_FOUND_TEXT
    assert message.metadata["citations"] == []


# --- turns that keep their own answer ------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ctx_fields",
    [
        pytest.param({"context": {"use_knowledge": False}, "rag_citations": []}, id="knowledge-off"),
        pytest.param({"context": {"delegation_depth": 1}, "rag_citations": KEPT}, id="a-delegate"),
        pytest.param(
            {"execution_history": [{"tool": "run_shell", "status": "success"}], "rag_citations": KEPT, "iteration": 2},
            id="a-tool-ran",
        ),
    ],
)
async def test_the_model_s_error_stays(mock_rag_service, ctx_fields):
    items = await _turn(FakeHttpClient(FakeReply(503)), mock_rag_service, **ctx_fields)

    assert _texts(items) == ["LLM service error: 503"]
    mock_rag_service.advanced_search.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", [asyncio.CancelledError, ProviderTurnRefused], ids=["stopped", "refused"])
async def test_a_stopped_or_refused_turn_stays_as_it_is(mock_rag_service, ending):
    with pytest.raises(ending):
        await _turn(FakeHttpClient(error=ending("no")), mock_rag_service, context=NOT_SEARCHED)

    mock_rag_service.advanced_search.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_model_that_answers_is_not_replaced(mock_rag_service):
    reply = FakeReply(200, FakeStreamBody([ollama_chunk("Port 1234.", done=True)]))

    items = await _turn(FakeHttpClient(reply), mock_rag_service, rag_citations=KEPT)

    assert items[-1][0] == "Port 1234."
    assert KNOWLEDGE_LOOKUP_TYPE not in [getattr(item, "type", None) for item in items]


# --- what is stored, and what a later model reads -------------------------------------------------


def _user(text):
    return {"sender": "user", "text": text, "messageType": "default"}


async def _whole_turn(monkeypatch, history, status, service=None):
    """One turn through the compiled graph, whose model call answers *status*: what was shown, stored, and kept."""
    manager = _graph_manager()
    del manager._persist_workflow_messages  # the real writer, into *history*
    manager._persist_conversation = AsyncMock()
    manager.knowledge_service = service
    kept = KEPT if service else []
    manager._create_llm_iteration_context = lambda *args, **kwargs: _ctx(used_knowledge=bool(kept), rag_citations=kept)
    monkeypatch.setattr("autobot_shared.http_client.get_http_client", lambda: FakeHttpClient(FakeReply(status)))
    _switched(monkeypatch, None)
    with _world(_no_backup()):
        shown = [message async for message in manager.process_message_stream("s", QUESTION)]
    (entry,) = history.sessions["s"]
    return shown, entry, manager._persist_conversation.await_args.args[3]


@pytest.mark.asyncio
@pytest.mark.usefixtures("http")
async def test_the_whole_turn_stores_the_lookup_and_no_model_reads_it(monkeypatch, mock_rag_service, history):
    """The compiled graph, from the question to the store."""
    service = ChatKnowledgeService(mock_rag_service, enable_doc_search=False)

    shown, entry, said_to_next_turn = await _whole_turn(monkeypatch, history, 404, service)

    assert (entry["sender"], entry["messageType"]) == ("assistant", KNOWLEDGE_LOOKUP_TYPE)
    assert entry["text"].startswith(FOUND_TEXT) and KEPT[1]["content"] in entry["text"]
    assert [c["id"] for c in entry["metadata"]["citations"]] == ["fact1", "fact2"]
    assert len(entry["sources"]) == 2 and "AI Training Data" not in str(entry)
    assert "model" not in entry["metadata"]
    lookups = [message for message in shown if message.type == KNOWLEDGE_LOOKUP_TYPE]
    assert lookups and {message.id for message in lookups} == {entry["id"]}  # one bubble, the stored one
    assert [message for message in shown if message.type == "error"] == []
    assert said_to_next_turn == ""

    asked = _user(QUESTION)
    assert project_turn_pairs([asked, entry]) == []
    assert [m["content"] for m in as_llm_messages([asked, entry])] == [QUESTION]
    saved_again = {"sender": "assistant", "text": entry["text"], "metadata": {"message_type": KNOWLEDGE_LOOKUP_TYPE}}
    assert message_type(saved_again) == KNOWLEDGE_LOOKUP_TYPE  # the page's copy has the type only there
    assert [m["content"] for m in as_llm_messages([asked, saved_again])] == [QUESTION]
    said = {**entry, "messageType": "response", "metadata": {}}  # the type alone keeps it out
    assert len(project_turn_pairs([asked, said])) == 1 and len(as_llm_messages([asked, said])) == 2


@pytest.mark.asyncio
@pytest.mark.usefixtures("http")
async def test_an_error_stored_as_the_answer_names_no_model_and_no_source(monkeypatch, history):
    _, entry, _ = await _whole_turn(monkeypatch, history, 503)

    assert (entry["sender"], entry["messageType"]) == ("assistant", "error")
    assert entry["text"] == "LLM service error: 503"
    attach_answer_proof(entry, model="primary-model", rag_citations=KEPT, used_knowledge=True)  # again, with passages
    assert not entry.get("sources") and "citations" not in entry["metadata"]
    assert "model" not in entry["metadata"] and "AI Training Data" not in str(entry)
