# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A small knowledge base whose deletes are the real ones, for the tests of approved removals (#21886, #21383).

Real: the selected-facts and collection deletes, ``bulk_delete``, ``delete_fact_as_listed``, the fingerprints and the
read of a fact. In memory: Redis and the durable rows. ``delete_fact_if_unchanged`` is a faithful stand-in for the one
write they all end in: it compares the row, then removes the row and the hash.
"""

import json

from autobot_shared.redis_utils import decode_redis_value
from knowledge.bulk import BulkOperationsMixin
from knowledge.collections import CollectionsMixin
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.fact_projection import FactProjectionMixin
from knowledge.selected_delete import SelectedFactsDeleteMixin
from testkit.fake_redis_pipeline import FakePipeline


class SyncStore:
    """The reads the mixins make on ``redis_client``."""

    def __init__(self, hashes: dict) -> None:
        self.hashes = hashes

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def hmget(self, key, *names):
        wanted = names[0] if names and isinstance(names[0], list) else names
        return [self.hashes.get(key, {}).get(name) for name in wanted]

    def pipeline(self):
        return FakePipeline(self)


class AsyncStore:
    """The async surface behind ``redis()``, over the same hashes."""

    def __init__(self, hashes: dict, sets: dict) -> None:
        self.hashes, self.sets = hashes, sets

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def smembers(self, key):
        return set(self.sets.get(key, ()))

    async def srem(self, key, *members):
        self.sets.get(key, set()).difference_update(members)

    async def scard(self, key):
        return len(self.sets.get(key, ()))

    async def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field] = value

    async def delete(self, *keys):
        for key in keys:
            self.hashes.pop(key, None)
            self.sets.pop(key, None)


class KnowledgeBase(SelectedFactsDeleteMixin, CollectionsMixin, BulkOperationsMixin, FactProjectionMixin):
    """The production class's name, with the mixins under test."""

    chromadb_collection = "kb_facts"

    def __init__(self, facts: list[str], collections: dict[str, set[str]], events: list | None = None) -> None:
        self.hashes: dict[str, dict] = {}
        self.sets: dict[str, set] = {"collection:all": set(collections)}
        self.rows: dict[str, dict] = {}
        self.redis_client, self._redis = SyncStore(self.hashes), AsyncStore(self.hashes, self.sets)
        self.failing: set[str] = set()
        self.deleted: list[str] = []
        self.bm25_refreshes = 0
        self.events = events if events is not None else []
        for fid in facts:
            self.write(fid, fid)
        for number, (cid, members) in enumerate(collections.items(), start=1):
            self.hashes[f"collection:{cid}"] = {"name": f"Name {cid}", "created_at": f"t{number}"}
            for fid in members:
                self.add(cid, fid)

    def write(self, fid: str, content: str) -> None:
        """Store a fact the way a write does: the row, and the hash that shows it."""
        self.rows[fid] = {"content": content, "metadata": {}, "content_hash": None}
        self.hashes[f"fact:{fid}"] = {"content": content, "metadata": json.dumps({})}

    def add(self, cid: str, fid: str) -> None:
        self.sets.setdefault(f"collection:facts:{cid}", set()).add(fid)
        self.sets.setdefault(f"fact:collections:{fid}", set()).add(cid)
        self.hashes[f"collection:{cid}"]["fact_count"] = len(self.sets[f"collection:facts:{cid}"])

    def forget(self, fid: str) -> None:
        self.rows.pop(fid, None)
        self.hashes.pop(f"fact:{fid}", None)
        self.deleted.append(fid)
        self.events.append("delete")

    @property
    def facts(self) -> set[str]:
        return set(self.rows) | {k.removeprefix("fact:") for k in self.hashes if k.startswith("fact:")}

    @property
    def collections(self) -> dict[str, set[str]]:
        found = [key.removeprefix("collection:") for key in self.hashes if key.startswith("collection:")]
        return {cid: set(self.sets.get(f"collection:facts:{cid}", ())) for cid in found}

    async def load_fact(self, fid):
        """What ``fact_store.load_fact`` answers; a test patches it in."""
        return self.rows.get(fid)

    def redis_ready(self) -> bool:
        return True

    def redis(self):
        return self._redis

    def _decode_fact_data(self, fact_data):
        return {decode_redis_value(k): v for k, v in fact_data.items()}

    def _schedule_bm25_refresh(self) -> None:
        self.bm25_refreshes += 1

    async def delete_fact_if_unchanged(self, fact_id, checked, *, _skip_bm25_refresh=False) -> dict:
        if fact_id in self.failing:
            return {"status": "error", "message": "Knowledge operation failed"}
        if await self._read_fact_for_write(fact_id) is None:
            return {"status": "error", "message": FACT_NOT_FOUND, "fact_id": fact_id}
        if self.rows.get(fact_id) != checked:
            return {"status": "changed", "fact_id": fact_id}
        self.forget(fact_id)
        return {"status": "success", "fact_id": fact_id}
