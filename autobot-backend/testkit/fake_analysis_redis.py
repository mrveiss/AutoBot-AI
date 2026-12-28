# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An in-memory Redis for the code-intelligence analysis store tests, shared by the test files that cover it."""

from __future__ import annotations

from datetime import datetime, timezone

from api import code_intelligence_analysis_store as store
from autobot_shared.status_enums import Severity
from testkit.fake_redis_pipeline import FakeAsyncPipeline


class FakeAnalysisRedis:
    """Async stand-in for the Redis calls the store makes; it models key types like the server (WRONGTYPE)."""

    def __init__(self):
        self.data, self.ttls = {}, {}

    def _of(self, key, kind):
        if key in self.data and not isinstance(self.data[key], kind):
            raise RuntimeError("WRONGTYPE Operation against a key holding the wrong kind of value")
        return self.data.setdefault(key, kind())

    @property
    def values(self):
        return {k: v for k, v in self.data.items() if isinstance(v, str)}

    @property
    def index(self):
        return self.data.get(store.ANALYSIS_INDEX_KEY, {})

    def pipeline(self, transaction=True):
        return FakeAsyncPipeline(self, transaction=transaction)

    async def eval(self, script, numkeys, key, *args):
        """Emulates the store scripts (each atomic, as on the server)."""
        if script is store._DROP_LATEST_LUA:
            return self._drop_latest_if(key, args[0], set(args[1:]))
        z = self._of(key, dict)
        ordered = sorted(z, key=z.get)
        if script is store._TRIM_LUA:
            picked = ordered[: max(len(z) - int(args[0]), 0)]
        elif script is store._EXPIRE_LUA:
            picked = [k for k in ordered if z[k] <= float(args[0])]
        else:
            raise AssertionError("unexpected script")
        for k in picked:
            del z[k]
        return picked

    def _drop_latest_if(self, key, name, ids):
        h = self._of(key, dict)
        return 1 if h.get(name) in ids and h.pop(name) else 0

    async def set(self, key, value, ex=None):
        self.data[key], self.ttls[key] = value, ex

    async def get(self, key):
        return self._of(key, str) if key in self.data else None

    async def delete(self, *keys):
        return sum(1 for k in keys if self.data.pop(k, None) is not None)

    async def exists(self, key):
        return int(key in self.data)

    async def expire(self, key, seconds):
        self.ttls[key] = seconds

    async def zadd(self, key, mapping):
        self._of(key, dict).update(mapping)

    async def zrem(self, key, *members):
        return sum(1 for m in members if self._of(key, dict).pop(m, None) is not None)

    async def zcard(self, key):
        return len(self._of(key, dict))

    async def zrange(self, key, start, stop):
        z = self._of(key, dict)
        return sorted(z, key=z.get)[start : stop + 1]

    async def zrevrange(self, key, start, stop):
        z = self._of(key, dict)
        return sorted(z, key=z.get, reverse=True)[start : stop + 1]

    async def zrevrangebyscore(self, key, high, low, start=0, num=None):
        z = self._of(key, dict)
        return [k for k in sorted(z, key=z.get, reverse=True) if z[k] >= low][start : start + num]

    async def zrangebyscore(self, key, low, high):
        z = self._of(key, dict)
        return [k for k in sorted(z, key=z.get) if z[k] <= high]

    async def zremrangebyscore(self, key, low, high):
        z = self._of(key, dict)
        for k in [k for k in z if z[k] <= high]:
            del z[k]

    async def hset(self, key, field, value):
        self._of(key, dict)[field] = value

    async def hget(self, key, field):
        return self._of(key, dict).get(field)

    async def hmget(self, key, fields):
        return [self._of(key, dict).get(f) for f in fields]

    async def hdel(self, key, *fields):
        return sum(1 for f in fields if self._of(key, dict).pop(f, None) is not None)

    async def mget(self, keys):
        self.mget_calls = getattr(self, "mget_calls", 0) + 1
        return [self._of(k, str) if k in self.data else None for k in keys]

    async def hvals(self, key):
        return list(self._of(key, dict).values())


def analysis_record(analysis_id, code="a = 1\n", quality=80.0, issues=0, filename="f.py", when=None):
    stamp = (when or datetime.now(tz=timezone.utc)).isoformat()
    return {
        "id": analysis_id,
        "code": code,
        "language": "python",
        "filename": filename,
        "metrics": {"maintainability_index": quality},
        "quality_score": quality,
        "issues": [{"severity": Severity.LOW.value, "category": "quality", "message": "m"}] * issues,
        "suggestions": [],
        "timestamp": stamp,
    }
