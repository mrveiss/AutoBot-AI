# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An in-memory Redis for the REAL ``AutoBotMemoryGraph`` (#23904): JSON documents, strings, sets and hashes.

RediSearch is refused, so the graph takes its own scan fallback. The two Lua scripts the graph
runs are mirrored in Python. ``failing`` names a command that raises, for a store that is down.
"""

import copy
import fnmatch
import json

from autobot_shared.redis_utils import COMPARE_AND_DELETE_LUA


class _Json:
    def __init__(self, redis: "FakeGraphRedis") -> None:
        self._redis = redis

    async def get(self, key):
        self._redis.check("json.get")
        return copy.deepcopy(self._redis.docs.get(key))

    async def set(self, key, path, value):
        self._redis.check("json.set")
        parent, leaf = self._walk(key, path)
        parent[leaf] = copy.deepcopy(value)

    async def arrappend(self, key, path, value):
        self._redis.check("json.arrappend")
        parent, leaf = self._walk(key, path)
        parent[leaf].append(copy.deepcopy(value))

    def _walk(self, key, path):
        """The container and name a ``$`` or ``$.a.b`` path points at."""
        parent, names = self._redis.docs, [key, *path.split(".")[1:]]
        for name in names[:-1]:
            parent = parent[name]
        return parent, names[-1]


class _Pipeline:
    def __init__(self, redis: "FakeGraphRedis") -> None:
        self._redis, self._keys = redis, []

    def json(self):
        return self

    def get(self, key):
        self._keys.append(key)

    async def execute(self):
        return [await self._redis.json().get(key) for key in self._keys]


class FakeGraphRedis:
    def __init__(self) -> None:
        self.docs, self.strings, self.sets, self.hashes, self.sorted_sets = {}, {}, {}, {}, {}
        self.failing: str | None = None

    def check(self, command: str) -> None:
        if self.failing == command:
            raise ConnectionError("graph store down")

    def json(self) -> _Json:
        return _Json(self)

    def pipeline(self, transaction=True) -> _Pipeline:
        return _Pipeline(self)

    async def execute_command(self, *_args):
        raise RuntimeError("no RediSearch here")

    async def eval(self, script, numkeys, *args):
        if script == COMPARE_AND_DELETE_LUA:
            key, expected = args
            return int(self.strings.get(key) == expected and self.strings.pop(key, None) is not None)
        index_key, doc_key, new_id, document, prefix = args  # entity_upsert.CLAIM_AND_WRITE_LUA
        existing = self.strings.get(index_key)
        if existing and f"{prefix}{existing}" in self.docs:
            return existing
        self.strings[index_key], self.docs[doc_key] = new_id, json.loads(document)
        return new_id

    async def scan_iter(self, match="*"):
        self.check("scan_iter")
        for key in [key for key in self.docs if fnmatch.fnmatchcase(key, match)]:
            yield key

    async def get(self, key):
        return self.strings.get(key)

    async def set(self, key, value, nx=False):
        if nx and key in self.strings:
            return None
        self.strings[key] = value
        return True

    async def delete(self, *keys):
        self.check("delete")
        stores = (self.docs, self.strings, self.sets, self.hashes, self.sorted_sets)
        return sum(store.pop(key, None) is not None for key in keys for store in stores)

    async def exists(self, key):
        return int(any(key in s for s in (self.docs, self.strings, self.sets, self.hashes, self.sorted_sets)))

    async def hset(self, key, mapping):
        self.hashes.setdefault(key, {}).update(mapping)

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def sadd(self, key, *members):
        self.sets.setdefault(key, set()).update(members)

    async def srem(self, key, *members):
        self.sets.get(key, set()).difference_update(members)

    async def smembers(self, key):
        return set(self.sets.get(key, set()))

    async def zadd(self, key, mapping):
        self.sorted_sets.setdefault(key, {}).update(mapping)

    async def zrem(self, key, *members):
        for member in members:
            self.sorted_sets.get(key, {}).pop(member, None)
