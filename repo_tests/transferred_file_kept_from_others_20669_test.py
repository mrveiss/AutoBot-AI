# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A conversation file moved into the knowledge base is found by its owner and by nobody else (#20669).

The real transfer, ``add_document``, ``store_fact`` and vector write, then the real permission clause against a
REAL in-memory ChromaDB: only that shows what the stored metadata and the clause mean together. The rows, Redis and
the embedding model are stand-ins. It lives under ``repo_tests/`` because ``autobot-backend/conftest.py`` replaces
``chromadb`` with a stub.
"""

from __future__ import annotations

import math
import uuid
from unittest.mock import AsyncMock, Mock

import pytest

chromadb = pytest.importorskip("chromadb")
if not list(getattr(chromadb, "__path__", []) or []):
    pytest.skip("chromadb is stubbed, not the real library", allow_module_level=True)

from llama_index.vector_stores.chroma import ChromaVectorStore  # noqa: E402

import conversation_file_transfer as transfer  # noqa: E402
from knowledge.documents import DocumentsMixin  # noqa: E402
from knowledge.facts import FactsMixin  # noqa: E402
from knowledge.search import SearchMixin  # noqa: E402
from knowledge.search_filters import augment_search_request_with_permissions  # noqa: E402
from knowledge.write_scope import caller_write_scope  # noqa: E402
from tests.helpers._storing_kb import StoringFakeKB  # noqa: E402

_TEXTS = {"alice": "The relay restarts at three.", "bob": "The invoice is due on Friday."}
_VECTORS = {_TEXTS["alice"]: [1.0, 0.0], _TEXTS["bob"]: [0.0, 1.0]}
_BOTH = [0.7, 0.7]  # as near to the one as to the other


class _KB(StoringFakeKB, DocumentsMixin):
    """The real document and fact writes, vector included, over rows and Redis in memory."""

    _space_checked_at = math.inf  # no look for another embedding space
    _vectorize_fact_in_chromadb = FactsMixin._vectorize_fact_in_chromadb
    _query_chromadb = SearchMixin._query_chromadb
    _mark_vectorization_succeeded = AsyncMock()


@pytest.fixture
def kb(monkeypatch):
    collection = chromadb.EphemeralClient().create_collection(f"t-{uuid.uuid4().hex}", embedding_function=None)
    embed = AsyncMock(side_effect=lambda text, **_kwargs: _VECTORS[text])
    monkeypatch.setattr("knowledge.facts._generate_embedding_with_npu_fallback", embed)
    monkeypatch.setattr("knowledge.tiering.get_tier_manager", Mock(return_value=Mock(record_access=AsyncMock())))
    with _KB(vector_store=ChromaVectorStore(chroma_collection=collection)).rows_patched() as ready:
        monkeypatch.setattr(transfer, "get_knowledge_base_async", AsyncMock(return_value=ready))
        yield ready


async def _transfer(tmp_path, person: str, role: str) -> str:
    """*person* moves a file with their text out of a chat; the answer is its id."""
    path = tmp_path / f"{person}.txt"
    path.write_text(_TEXTS[person], encoding="utf-8")
    info = {
        "file_id": f"file-{person}",
        "file_path": str(path),
        "original_filename": path.name,
        "session_id": f"chat-{person}",
        "uploaded_by": "victim",  # may be an agent's name from a request: it owns nothing
    }
    with caller_write_scope(person, None, role):
        await transfer.transfer_one(info, "kb", None, ["t"], person, owner_id=person)
    return info["file_id"]


async def _found_by(kb, person: str) -> list[str]:
    where = await augment_search_request_with_permissions("when", person)
    return (await kb._query_chromadb(_BOTH, 10, where=where))["ids"][0]


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["user", "admin"])
async def test_a_transferred_file_is_found_by_its_owner_only(kb, tmp_path, role):
    alices = await _transfer(tmp_path, "alice", role)
    bobs = await _transfer(tmp_path, "bob", "user")
    stored = await kb._query_chromadb(_BOTH, 10)
    assert sorted(stored["ids"][0]) == [alices, bobs], "without the clause a query meets both"

    assert await _found_by(kb, "alice") == [alices]
    assert await _found_by(kb, "bob") == [bobs]
    assert await _found_by(kb, "victim") == []
