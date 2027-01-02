# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A knowledge base whose real ingest and ``store_fact`` run, with the texts its search would find (#23881, #24057)."""

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import knowledge.document_ingest as ingest_module
from knowledge.bulk import BulkOperationsMixin
from knowledge.documents import DocumentsMixin
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.fact_store import content_hash
from tests.helpers._storing_kb import StoringFakeKB


class _Vectors:
    """The two deletes of a ChromaDB store, over the texts search would find."""

    def __init__(self):
        self.texts: dict = {}
        self._collection = SimpleNamespace(
            get=lambda **_: {"ids": [], "metadatas": []},  # one row per fact, under its id
            delete=lambda ids: [self.texts.pop(i, None) for i in ids],
        )

    def delete(self, fact_id):
        self.texts.pop(fact_id, None)


class SearchableKB(StoringFakeKB, DocumentsMixin, BulkOperationsMixin):
    def __init__(self):
        super().__init__(vector_store=_Vectors())

    async def _vectorize_fact_in_chromadb(self, fact_id, content, _metadata, *_args, **_kwargs):
        self.vector_store.texts.setdefault(fact_id, content)  # as ChromaDB's add: an id it has stays as it is
        return True

    async def _find_duplicate(self, *_args, **_kwargs):
        return {"fact_id": next(iter(self.rows))} if self.rows else None  # something similar is always there

    async def delete_fact(self, fact_id, **_kwargs):
        if (row := self.rows.pop(fact_id, None)) is None:
            return {"status": "error", "message": FACT_NOT_FOUND}
        self.vector_store.delete(fact_id)
        self.redis_client.delete("fact:%s" % fact_id)
        self.redis_client.delete("content_hash:%s" % content_hash(row["content"]))
        return {"status": "success"}

    @property
    def found(self) -> list[str]:
        """What search can find, which has to be what is stored."""
        assert self.vector_store.texts == {fact_id: row["content"] for fact_id, row in self.rows.items()}
        return sorted(self.vector_store.texts.values())


@contextmanager
def searchable_kb():
    """A document's chunks are its paragraphs."""
    with (
        patch.object(ingest_module, "chunk_plain_text", lambda text, _tokens: text.split("\n\n")),
        SearchableKB().rows_patched() as ready,
    ):
        yield ready
