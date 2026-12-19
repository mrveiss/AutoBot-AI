# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A hand-rolled Redis for the remote approval routing tests (#23307).

``FakeRedis`` keeps hashes and TTLs, hands out the one shared pipeline fake (``testkit.fake_redis_pipeline``,
whose queued commands apply only on ``execute()``), and has an ``eval`` that mirrors the comparison in
``_REVOKE_IF_UNCHANGED_LUA``. It proves call shape, not Redis semantics; the real script runs through
fakeredis in remote_target_verification_23307_test.py.
Two test files used to carry identical copies of this class.
"""

from testkit.fake_redis_pipeline import FakeAsyncPipeline


class FakeRedis:
    def __init__(self):
        self.hashes = {}
        self.ttls = {}
        self._pipelines = []

    @property
    def transactions(self):
        """How many MULTI/EXEC batches reached EXEC, across every pipeline handed out."""
        return sum(len(pipe.executed) for pipe in self._pipelines)

    def pipeline(self, transaction=True):
        pipe = FakeAsyncPipeline(self, transaction=transaction)
        self._pipelines.append(pipe)
        return pipe

    async def hset(self, key, mapping):
        self.hashes[key] = {k: v.encode() for k, v in mapping.items()}

    async def expire(self, key, ttl):
        self.ttls[key] = ttl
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
