# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An in-memory Redis for the REAL ``AutoBotMemoryGraph`` (#23904): JSON documents, strings, sets and hashes.

RediSearch is refused, so the graph takes its own scan fallback. It does NOT run Lua: each script the
graph sends is mirrored in Python, and the scripts themselves run against a real server in
``tests/memory_graph/test_chat_scripts_real_redis_23904.py``.

``failing`` raises for a ``(command, key)`` it accepts, for a store that fails part-way. ``before`` and
``after`` run a coroutine around one script, once, to interleave another writer without sleeps.
"""

import copy
import fnmatch
import json

from autobot_memory_graph import chat_scripts, entity_upsert
from autobot_shared.redis_utils import COMPARE_AND_DELETE_LUA


class _Json:
    def __init__(self, redis: "FakeGraphRedis") -> None:
        self._redis = redis

    async def get(self, key):
        self._redis.check("json.get", key)
        return copy.deepcopy(self._redis.docs.get(key))

    async def set(self, key, path, value):
        self._redis.check("json.set", key)
        parent, leaf = self._walk(key, path)
        parent[leaf] = copy.deepcopy(value)

    async def arrappend(self, key, path, value):
        self._redis.check("json.arrappend", key)
        parent, leaf = self._walk(key, path)
        parent[leaf].append(copy.deepcopy(value))

    def _walk(self, key, path):
        """The container and name a ``$`` or ``$.a.b`` path points at."""
        parent, names = self._redis.docs, [key, *path.split(".")[1:]]
        for name in names[:-1]:
            parent = parent[name]
        return parent, names[-1]


class _Pipeline:
    """Batched reads, or the writes of one MULTI: every queued write is checked before any is applied."""

    def __init__(self, redis: "FakeGraphRedis") -> None:
        self._redis, self._keys, self._writes = redis, [], []

    def json(self):
        return self

    def get(self, key):
        self._keys.append(key)

    def zrem(self, key, *members):
        self._writes.append(("zrem", key, members))

    def srem(self, key, *members):
        self._writes.append(("srem", key, members))

    def delete(self, key):
        self._writes.append(("delete", key, ()))

    async def execute(self):
        for command, key, _members in self._writes:
            self._redis.check(command, key)
        for command, key, members in self._writes:
            await getattr(self._redis, command)(key, *members)
        return [await self._redis.json().get(key) for key in self._keys]


class FakeGraphRedis:
    def __init__(self) -> None:
        self.docs, self.strings, self.sets, self.hashes, self.sorted_sets = {}, {}, {}, {}, {}
        self.ttls = {}
        self.failing = None  # (command, key) -> bool
        self.before, self.after = {}, {}  # script -> coroutine function, run once

    def check(self, command: str, key: str = "") -> None:
        if self.failing and self.failing(command, key):
            raise ConnectionError("graph store down")

    def json(self) -> _Json:
        return _Json(self)

    def pipeline(self, transaction=True) -> _Pipeline:
        return _Pipeline(self)

    async def execute_command(self, *_args):
        raise RuntimeError("no RediSearch here")

    async def eval(self, script, numkeys, *args):
        if script in self.before:
            await self.before.pop(script)()
        self.check("eval", args[0])
        mirrors = {
            COMPARE_AND_DELETE_LUA: self._compare_and_delete,
            entity_upsert.CLAIM_AND_WRITE_LUA: self._claim_and_write,
            chat_scripts.RECORD_WRITER_LUA: self._record_writer,
            chat_scripts.RELEASE_ENTITY_LUA: self._release_entity,
            chat_scripts.DROP_RELATIONS_LUA: self._drop_relations,
        }
        result = mirrors[script](*args)  # no await inside: atomic, as a script is
        if script in self.after:
            await self.after.pop(script)()
        return result

    def _compare_and_delete(self, key, expected):
        return int(self.strings.get(key) == expected and self.strings.pop(key, None) is not None)

    def _claim_and_write(self, index_key, doc_key, new_id, document, prefix):
        existing = self.strings.get(index_key)
        if existing and f"{prefix}{existing}" in self.docs:
            if not entity_upsert.entity_is_claimed(self.docs[f"{prefix}{existing}"]):
                return existing
        self.strings[index_key], self.docs[doc_key] = new_id, json.loads(document)
        return new_id

    def _record_writer(self, key, chat):
        if key not in self.docs:
            return 0
        meta = self.docs[key].get("metadata")
        if not isinstance(meta, dict):
            self.docs[key]["metadata"] = {"shared_writers": True}
            return 1
        if isinstance(meta.get("deleting"), str):
            return 0
        writers = meta.get("writer_chats")
        if chat and isinstance(writers, list):
            if chat not in writers:
                writers.append(chat)
        elif not chat or writers is not None or meta.get("session_id") != chat:
            meta["shared_writers"] = True
        return 1

    def _release_entity(self, key, name_key, kept_key, chat, entity_id, own, never, ttl):
        meta = self.docs.get(key, {}).get("metadata")
        if not isinstance(meta, dict):
            return "none"
        if isinstance(meta.get("deleting"), str):
            return "remove" if meta["deleting"] == chat else "none"
        writers = meta.get("writer_chats")
        listed = isinstance(writers, list)
        named = chat in writers if listed else writers == chat
        if not (named or meta.get("session_id") == chat):
            return "none"
        kind = str(self.docs[key].get("type", "")).lower()
        only = listed and bool(writers) and all(writer == chat for writer in writers)
        sole = only or (writers is None and kind in json.loads(own) and meta.get("session_id") == chat)
        if sole and kind not in json.loads(never) and meta.get("shared_writers") is not True:
            meta["deleting"] = chat
            self._compare_and_delete(name_key, entity_id)
            return "remove"
        if listed:
            meta["writer_chats"] = [writer for writer in writers if writer != chat]
        if meta.get("session_id") == chat:
            meta["session_id"] = meta["writer_chats"][0] if listed and meta["writer_chats"] else None
        self.sets.setdefault(kept_key, set()).add(entity_id)
        self.ttls[kept_key] = int(ttl)
        return "kept"

    def _drop_relations(self, key, matchers):
        relations = self.docs.get(key, {}).get("relations")
        if not relations:
            return 0

        def value(relation, field):
            return (relation.get("metadata") or {}).get("session_id") if field == "chat" else relation.get(field)

        wanted = json.loads(matchers)
        kept = [r for r in relations if not any(all(value(r, f) == v for f, v in m.items()) for m in wanted)]
        self.docs[key]["relations"] = kept
        return len(relations) - len(kept)

    async def scan_iter(self, match="*", count=None):
        self.check("scan_iter", match)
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
        for key in keys:
            self.check("delete", key)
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
        self.check("srem", key)
        self.sets.get(key, set()).difference_update(members)

    async def smembers(self, key):
        return set(self.sets.get(key, set()))

    async def zadd(self, key, mapping):
        self.sorted_sets.setdefault(key, {}).update(mapping)

    async def zrem(self, key, *members):
        self.check("zrem", key)
        for member in members:
            self.sorted_sets.get(key, {}).pop(member, None)
