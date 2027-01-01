# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A fake KnowledgeBase whose real ``store_fact`` runs, for tests of what it stores and answers (#18122)."""

from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

from autobot_shared.redis_utils import COMPARE_AND_DELETE_LUA
from knowledge import fact_store
from knowledge.facts import FactsMixin
from knowledge.ownership import KnowledgeOwnership
from tests.helpers._fake_kb import FactsFakeKB


class _DictRedis:
    """The few sync Redis commands ``store_fact`` and its dedup lookups use, over dicts."""

    def __init__(self):
        self.strings: dict = {}
        self.hashes: dict = {}
        self.sets: dict = {}

    def get(self, key):
        return self.strings.get(key)

    def set(self, key, value):
        self.strings[key] = value

    def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    def hsetnx(self, key, field, value):
        self.hashes.setdefault(key, {}).setdefault(field, value)

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def delete(self, key):
        self.strings.pop(key, None)
        self.hashes.pop(key, None)

    def eval(self, script, _numkeys, key, expected):
        assert script == COMPARE_AND_DELETE_LUA, "the fake models only the compare-and-delete of a mapping"
        if self.strings.get(key) == expected:
            del self.strings[key]

    def exists(self, key):
        return key in self.hashes or key in self.strings

    def expire(self, key, ttl):
        pass

    def sadd(self, key, *values):
        self.sets.setdefault(key, set()).update(values)


class StoringFakeKB(FactsFakeKB):
    """``FactsFakeKB`` whose real ``store_fact`` runs, dedup included, over in-memory rows and Redis (#18122).

    Patch ``knowledge.fact_store``'s row functions with :meth:`rows_patched`, and nothing inside ``store_fact``'s
    duplicate check. No embedding is made; pass *vector_store* to exercise the near-duplicate path.
    """

    def __init__(self, vector_store=None):
        super().__init__(vector_store=vector_store)
        self.redis_client = _DictRedis()
        self.ownership_manager = KnowledgeOwnership(self.redis_client)
        self.rows: dict = {}

    async def _vectorize_fact_in_chromadb(self, *_args, **_kwargs):
        pass

    async def _fact_to_replace(self, fact_id):
        return await self._read_fact_for_write(fact_id)

    async def _still_holds(self, fact_id, digest):
        return await FactsMixin._still_holds(self, fact_id, digest)

    @contextmanager
    def rows_patched(self):
        async def persist(fact_id, content, metadata, *, hash_content=None):
            digest = fact_store.content_hash(hash_content if hash_content is not None else content)
            self.rows[fact_id] = {"content": content, "metadata": dict(metadata), "content_hash": digest}

        async def load(fact_id):
            return self.rows.get(fact_id)

        async def by_hash(digest):
            return [(fact_id, row["metadata"]) for fact_id, row in self.rows.items() if row["content_hash"] == digest]

        async def by_unique_key(key):
            return [fact_id for fact_id, row in self.rows.items() if row["metadata"].get("unique_key") == key]

        async def hashes(fact_ids):
            held = {fact_id: self.rows[fact_id] for fact_id in fact_ids if fact_id in self.rows}
            return {fact_id: (row["content_hash"], row["metadata"]) for fact_id, row in held.items()}

        async def of_file(folder_id, file_path):
            place = {"folder_id": folder_id, "file_path": file_path}
            return [(i, row["metadata"]) for i, row in self.rows.items() if place.items() <= row["metadata"].items()]

        async def of_document(doc_id, chunk_prefix):
            return [row["metadata"] for i, row in self.rows.items() if i == doc_id or i.startswith(chunk_prefix)]

        with (
            patch.object(fact_store, "metadata_of_document", of_document),
            patch.object(fact_store, "digests_and_metadata", hashes),
            patch.object(fact_store, "facts_of_watched_file", of_file),
            patch.object(fact_store, "persist_fact", persist),
            patch.object(fact_store, "load_fact", load),
            patch.object(fact_store, "facts_for_content_hash", by_hash),
            patch.object(fact_store, "fact_ids_for_unique_key", by_unique_key),
            patch("knowledge.fact_entries.index_ownership", AsyncMock()),
        ):
            yield self
