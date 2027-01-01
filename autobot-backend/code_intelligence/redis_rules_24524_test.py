# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each Redis rule reports its real case and none of the false ones (#24524)."""

import textwrap

import pytest

from code_intelligence.redis_optimizer import RedisOptimizer

_REAL = [
    (
        "blocking_in_async",
        """
        async def f(key):
            client = get_redis_client(database="main")
            return client.get(key)
        """,
    ),
    (
        "blocking_in_async",
        """
        class A:
            def __init__(self):
                self.redis = get_redis_client(async_client=False)

            async def f(self, key):
                return self.redis.get(key)
        """,
    ),
    (
        "blocking_in_async",
        """
        async def f(key):
            pipe = get_redis_client().pipeline()
            pipe.get(key)
            return pipe.execute()
        """,
    ),
    (
        "loop_operations",
        """
        async def f(redis_client, keys):
            for group in keys:
                for key in group:
                    await redis_client.hget(key, "a")
        """,
    ),
    (
        "sequential_gets",
        """
        async def f(redis_client):
            a = await redis_client.get("a")
            b = await redis_client.get("b")
        """,
    ),
    (
        "read_modify_write",
        """
        async def f(redis_client, key):
            count = await redis_client.get(key)
            await redis_client.set(key, int(count) + 1)
        """,
    ),
    (
        "cache_stampede_risk",
        """
        async def f(redis_client, key):
            cached = await redis_client.get(key)
            if cached is None:
                value = await build(key)
                await redis_client.set(key, value, ex=60)
        """,
    ),
    (
        "connection_per_request",
        """
        def f():
            return redis.Redis(host=HOST)
        """,
    ),
    (
        "inefficient_scan",
        """
        async def f(redis_client):
            return await redis_client.keys("a:*")
        """,
    ),
    (
        "inefficient_scan",
        """
        class Cache:
            async def start(self):
                self.client = await get_async_redis_client()

            def stop(self):
                self.client = None

            async def clear(self):
                return await self.client.keys("cache:*")
        """,
    ),
    (
        "blocking_in_async",
        """
        class Middleware:
            def __init__(self):
                try:
                    self.client = get_redis_client(database="main", async_client=False)
                except Exception:
                    self.client = None

            async def read(self, key):
                return self.client.get(key)
        """,
    ),
    (
        "blocking_in_async",
        """
        def _redis_or_503():
            redis_client = get_redis_client(database="main")
            return redis_client

        async def read_job(job_id):
            redis_client = _redis_or_503()
            return redis_client.get(job_id)
        """,
    ),
    (
        "blocking_in_async",
        """
        class Recovery:
            def __init__(self):
                self._redis: Any | None = None

            def _get_redis(self):
                if self._redis is None:
                    self._redis = get_redis_client(async_client=False, database="main")
                return self._redis

            async def count(self, key):
                redis = self._get_redis()
                redis.incr(key)
        """,
    ),
    (
        "inefficient_scan",
        """
        class Trust:
            def _redis(self):
                return get_redis_client(database="main")

            def list_peers(self):
                r = self._redis()
                return r.keys("a2a:trust:*")
        """,
    ),
    (
        "read_modify_write",
        """
        async def create_board(kb, board_id, entry):
            redis_client = kb.redis()
            existing = await redis_client.hget(_BOARDS_KEY, board_id)
            if existing:
                raise HTTPException(status_code=409)
            await redis_client.hset(_BOARDS_KEY, board_id, json.dumps(entry))
        """,
    ),
    (
        "read_modify_write",
        """
        async def step(redis_client):
            steps = int(await redis_client.get(KEY) or 0) + 1
            await redis_client.set(KEY, str(steps))
        """,
    ),
    (
        "read_modify_write",
        """
        async def push(redis_client, key, item):
            items = json.loads(await redis_client.get(key))
            items.append(item)
            await redis_client.set(key, json.dumps(items))
        """,
    ),
    (
        "string_to_hash",
        """
        async def f(redis_client, a, b, c):
            await redis_client.set(f"user:name:{a}", a, ex=60)
            await redis_client.set(f"user:mail:{b}", b, ex=60)
            await redis_client.set(f"user:role:{c}", c, ex=60)
        """,
    ),
    (
        "missing_expiry",
        """
        async def f(redis_client, key, value):
            await redis_client.set(key, value)
        """,
    ),
    (
        "sequential_sets",
        """
        async def f(redis_client, a, b):
            await redis_client.set("a", a, ex=60)
            await redis_client.set("b", b, ex=60)
        """,
    ),
    (
        "read_modify_write",
        """
        async def set_latest_unless_newer(redis, name, candidate):
            current = await redis.hget(LATEST, name)
            if current and current >= candidate:
                return
            await redis.hset(LATEST, name, candidate)
        """,
    ),
]

_FALSE = [
    (
        "blocking_in_async",
        """
        async def f(key):
            client = await get_redis_client(async_client=True)
            return await client.get(key)
        """,
    ),
    (
        "blocking_in_async",
        """
        async def f(key):
            client = get_redis_client()
            await asyncio.to_thread(client.get, key)

        def g(key):
            return get_redis_client().get(key)
        """,
    ),
    (
        "loop_operations",
        """
        async def f(redis_client, items):
            async with redis_client.pipeline() as pipe:
                for item in items:
                    pipe.hset(item, "a", "b")
        """,
    ),
    (
        "loop_operations",
        """
        async def f(redis_client):
            cursor = 0
            while True:
                cursor, keys = await redis_client.scan(cursor)
                await redis_client.delete(*keys)
        """,
    ),
    (
        "loop_operations",
        """
        def f(names):
            redis_stats = load_redis_health()
            for name in names:
                redis_stats.get(name)
        """,
    ),
    (
        "sequential_gets",
        """
        async def f(redis_client):
            key = await redis_client.get("pointer")
            value = await redis_client.get(key)
        """,
    ),
    (
        "read_modify_write",
        """
        async def load(redis_client, key):
            return await redis_client.get(key)

        async def save(redis_client, key, value):
            await redis_client.set(key, value)
        """,
    ),
    (
        "cache_stampede_risk",
        """
        async def load(redis_client, key):
            value = await redis_client.get(key)
            if not value:
                return None

        async def save(redis_client, key, value):
            await redis_client.set(key, value)
        """,
    ),
    (
        "connection_per_request",
        """
        HELP = "never call redis.Redis(host) directly"
        """,
    ),
    (
        "string_to_hash",
        """
        async def f(redis_client, a, b, c):
            await redis_client.get(f"{a}")
            await redis_client.get(f"{b}")
            await redis_client.get(f"{c}")
        """,
    ),
    (
        "blocking_in_async",
        """
        class Cache:
            def __init__(self):
                self.client = get_redis_client(async_client=False)

            async def start(self):
                self.client = await get_async_redis_client()

            async def read(self, key):
                return self.client.get(key)
        """,
    ),
    (
        "missing_expiry",
        """
        async def f(redis_client, key, value):
            await redis_client.set(key, value, ex=60)
        """,
    ),
    (
        "sequential_sets",
        """
        async def f(redis_client):
            a = await redis_client.incr("a")
            await redis_client.set("b", a, ex=60)
        """,
    ),
    (
        "blocking_in_async",
        """
        client = get_redis_client()

        async def f():
            client = {}
            return client.get("a")
        """,
    ),
    (
        "inefficient_scan",
        """
        async def f(redis_client, data):
            async for key in redis_client.scan_iter("a:*"):
                print(key, data.keys())
        """,
    ),
]


def _scan(tmp_path, code):
    target = tmp_path / "sample.py"
    target.write_text(textwrap.dedent(code), encoding="utf-8")
    return RedisOptimizer().analyze_file(str(target))


def _kinds(findings):
    return [finding.optimization_type.value for finding in findings]


@pytest.mark.parametrize("rule,code", _REAL)
def test_real_case_is_reported_once(tmp_path, rule, code):
    assert _kinds(_scan(tmp_path, code)).count(rule) == 1


@pytest.mark.parametrize("rule,code", _FALSE)
def test_false_case_is_not_reported(tmp_path, rule, code):
    findings = _scan(tmp_path, code)
    assert findings.files_not_analysed == 0
    assert rule not in _kinds(findings)


def test_the_summary_states_the_suppressed_count(tmp_path):
    (tmp_path / "a.py").write_text('def f(redis_client):\n    redis_client.keys("*")  # noqa\n', encoding="utf-8")
    optimizer = RedisOptimizer(project_root=str(tmp_path))
    assert optimizer.analyze_directory() == []
    assert optimizer.get_summary()["suppressed_findings"] == 1
