# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Precision of the retrieval benchmark's corpus in a real, in-process ChromaDB (#4697).

The embeddings are the benchmark's own deterministic ones, so the only thing under test is the ranking of the real
index. ``autobot-backend/conftest.py`` replaces ``chromadb`` for the whole suite, so the index runs in a child
interpreter that imports nothing of ours: it reads vectors from stdin and answers with the ranked ids.
"""

import json
import subprocess
import sys

import pytest

from knowledge.rag_benchmarks import _GROUND_TRUTH, _TOPIC_DOCS, _deterministic_embed

pytestmark = pytest.mark.real_kb

_TOP_K = 5
_CHILD_TIMEOUT_SECONDS = 120

_PRECISION_QUERIES = (
    "Python list comprehensions and generator expressions",
    "PostgreSQL indexes and query performance",
    "TLS encryption and secure network communication",
    "RAG retrieval augmented generation embedding search",
    "cosine similarity precision at k evaluation metrics",
)
_TOPIC_QUERIES = {
    "Python asyncio event loop coroutines": "python",
    "PostgreSQL transaction ACID durability": "database",
    "HTTP load balancer reverse proxy nginx": "networking",
    "transformer self-attention language model tokens": "ml",
}

_CHILD = """
import json, sys
import chromadb
job = json.load(sys.stdin)
collection = chromadb.EphemeralClient().create_collection("precision", metadata={"hnsw:space": "cosine"})
collection.add(ids=job["ids"], embeddings=job["embeddings"], documents=job["documents"])
def rank():
    found = collection.query(query_embeddings=job["queries"], n_results=job["top_k"])
    return found["ids"]
print(json.dumps({"count": collection.count(), "first": rank(), "second": rank()}))
"""


@pytest.fixture(scope="module")
def answer():
    """The child's answer; ``first`` and ``second`` map each query to its ranked ids."""
    queries = [*_PRECISION_QUERIES, *_TOPIC_QUERIES]
    job = {
        "ids": [doc_id for doc_id, _, _ in _TOPIC_DOCS],
        "embeddings": [_deterministic_embed(text) for _, text, _ in _TOPIC_DOCS],
        "documents": [text for _, text, _ in _TOPIC_DOCS],
        "queries": [_deterministic_embed(query) for query in queries],
        "top_k": _TOP_K,
    }
    child = subprocess.run(
        [sys.executable, "-c", _CHILD],
        input=json.dumps(job),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=_CHILD_TIMEOUT_SECONDS,
    )
    if "No module named 'chromadb'" in child.stderr:
        pytest.skip("real chromadb is not installed in this environment")
    assert child.returncode == 0, child.stderr
    found = json.loads(child.stdout.splitlines()[-1])
    return {"count": found["count"], **{run: dict(zip(queries, found[run])) for run in ("first", "second")}}


def test_the_whole_corpus_is_in_the_collection(answer):
    assert answer["count"] == len(_TOPIC_DOCS)


@pytest.mark.parametrize("query", _PRECISION_QUERIES)
def test_an_expected_document_is_among_the_first_five(answer, query):
    retrieved = answer["first"][query]
    assert set(retrieved) & set(_GROUND_TRUTH[query]), f"expected one of {_GROUND_TRUTH[query]}, got {retrieved}"


@pytest.mark.parametrize(("query", "topic"), _TOPIC_QUERIES.items())
def test_the_first_document_is_about_the_topic_of_the_query(answer, query, topic):
    topics = {doc_id: doc_topic for doc_id, _, doc_topic in _TOPIC_DOCS}
    assert topics[answer["first"][query][0]] == topic


def test_the_same_query_gives_the_same_ranking_twice(answer):
    assert answer["first"] == answer["second"]
