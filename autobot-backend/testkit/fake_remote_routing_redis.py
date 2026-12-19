# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A hand-rolled Redis for the remote approval routing tests (#23307).

``FakeRedis`` keeps hashes, a MULTI/EXEC stand-in (``pipeline``) whose queued commands apply only on
``execute()``, and an ``eval`` that mirrors ``_REVOKE_IF_UNCHANGED_LUA``'s comparison. It proves call shape,
not Redis semantics; the real script runs through fakeredis in remote_target_verification_23307_test.py.
Two test files used to carry identical copies of this class.
"""


class _Pipe:
    """A MULTI/EXEC stand-in: queued commands apply together on execute()."""

    def __init__(self, redis):
        self._redis = redis
        self._ops = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    def delete(self, key):
        self._ops.append(lambda: self._redis.hashes.pop(key, None))
        return self

    def hset(self, key, mapping):
        self._ops.append(lambda: self._redis.hashes.__setitem__(key, {k: v.encode() for k, v in mapping.items()}))
        return self

    def expire(self, key, ttl):
        self._ops.append(lambda: self._redis.ttls.__setitem__(key, ttl))
        return self

    async def execute(self):
        for op in self._ops:
            op()
        self._redis.transactions += 1
        return [True] * len(self._ops)


class FakeRedis:
    def __init__(self):
        self.hashes = {}
        self.ttls = {}
        self.transactions = 0

    def pipeline(self, transaction=True):
        return _Pipe(self)

    async def hset(self, key, mapping):
        self.hashes[key] = {k: v.encode() for k, v in mapping.items()}

    async def expire(self, key, ttl):
        return True

    async def delete(self, key):
        self.hashes.pop(key, None)

    async def hgetall(self, key):
        return {k.encode(): v for k, v in self.hashes.get(key, {}).items()}

    async def eval(self, script, numkeys, key, secret_id, version, senders, reason, ttl):
        if key not in self.hashes:
            return 0
        stored = self.hashes[key]
        current = tuple(stored.get(f, b"").decode() for f in ("bound_secret_id", "bound_version", "allowed_senders"))
        if current != (secret_id, version, senders):
            return 0
        self.hashes[key] = {"revoked": reason.encode()}
        return 1
