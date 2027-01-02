# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for NPU code search agent - Issue #3290.

Covers:
- NPU device is used (not CPU fallback) when OpenVINO model is compiled on NPU
- CPU fallback is reported accurately when NPU is unavailable
- search_code() stats reflect actual device used, not just npu_available flag
- _fallback_word_matching sets npu_acceleration_used=False
- get_index_status exposes NPU utilisation fields
"""

import asyncio
import json
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agents.base_agent_types import AgentRequest
from agents.npu_code_search_agent import NPUCodeSearchAgent, NpuCodeSearchResult, SearchStats
from agents.npu_code_search_scan import ScanPattern, scan_patterns
from constants.ttl_constants import TTL_24_HOURS

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_agent(npu_available: bool = True) -> NPUCodeSearchAgent:
    """Construct a minimally-initialised NPUCodeSearchAgent for testing."""
    with (
        patch("agents.npu_code_search_agent.get_redis_client", return_value=MagicMock()),
        patch("agents.npu_code_search_agent.WorkerNode") as mock_worker,
    ):
        mock_worker.return_value.detect_capabilities.return_value = {
            "openvino_npu_available": npu_available,
        }
        # Patch Core so _init_npu doesn't need real OpenVINO
        with patch("agents.npu_code_search_agent.Core", MagicMock(), create=True):
            agent = NPUCodeSearchAgent.__new__(NPUCodeSearchAgent)
            # Manually set required attributes to avoid full __init__
            agent.logger = MagicMock()
            agent.redis_client = MagicMock()
            agent.redis_async_client = None
            agent.npu_available = npu_available
            agent.npu_search_engine = None
            agent.index_prefix = "autobot:code:index:"
            agent.search_cache_prefix = "autobot:search:cache:"
            agent.cache_ttl = 3600
            agent._index_locks = {}
            agent._npu_by_source = {}
            agent.stats = SearchStats(0, 0.0, False, False, 0)
            agent.supported_extensions = NPUCodeSearchAgent._get_supported_extensions()
            agent.language_patterns = NPUCodeSearchAgent._get_language_patterns()
    return agent


def _make_code_result(file_path: str = "foo.py", confidence: float = 0.9) -> NpuCodeSearchResult:
    return NpuCodeSearchResult(
        file_path=file_path,
        content="def foo(): pass",
        line_number=1,
        confidence=confidence,
        context_lines=[],
        metadata={"search_type": "semantic_embedding", "device_used": "npu"},
    )


# ---------------------------------------------------------------------------
# Tests: search_code() stats
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_search_code_stats_reflect_actual_device_npu():
    """search_code() must not overwrite npu_acceleration_used set by sub-methods."""
    agent = _make_agent(npu_available=True)
    expected_result = [_make_code_result()]

    # Simulate _execute_search_by_type setting stats via _search_code_embeddings
    async def _fake_execute(query, search_type, language, max_results, source_id, principal):
        agent.stats.npu_acceleration_used = True  # set by real embedding path
        return expected_result

    agent.redis_client.get = MagicMock(return_value=None)  # no cache hit

    async def _fake_redis_get(cache_key):
        return None

    async def _fake_redis_setex(key, ttl, value):
        pass

    with (
        patch.object(agent, "_execute_search_by_type", side_effect=_fake_execute),
        patch(
            "agents.npu_code_search_agent.asyncio.to_thread",
            new=AsyncMock(return_value=None),
        ),
    ):
        results = await agent.search_code("find auth function", search_type="semantic", source_id="src")

    assert results == expected_result
    # Issue #3290: npu_acceleration_used must reflect what _fake_execute set (True)
    assert agent.stats.npu_acceleration_used is True


@pytest.mark.asyncio
async def test_search_code_stats_reflect_actual_device_cpu_fallback():
    """When embedding search fails and word-matching runs, npu_acceleration_used=False."""
    agent = _make_agent(npu_available=True)

    async def _fake_execute(query, search_type, language, max_results, source_id, principal):
        # Simulate the fallback path having run (sets False)
        agent.stats.npu_acceleration_used = False
        return []

    with (
        patch.object(agent, "_execute_search_by_type", side_effect=_fake_execute),
        patch(
            "agents.npu_code_search_agent.asyncio.to_thread",
            new=AsyncMock(return_value=None),
        ),
    ):
        await agent.search_code("find something", search_type="semantic", source_id="src")

    # Issue #3290: must NOT override False with True just because npu_available=True
    assert agent.stats.npu_acceleration_used is False


# ---------------------------------------------------------------------------
# Tests: _fallback_word_matching
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fallback_word_matching_marks_npu_not_used():
    """_fallback_word_matching must set npu_acceleration_used=False."""
    agent = _make_agent(npu_available=True)
    agent.stats.npu_acceleration_used = True  # pretend it was set earlier
    agent.redis_client = _FakeRedis()  # a folder indexed and holding no files
    record = json.dumps({"key_format": 2, "indexed_files": 0})
    agent.redis_client.setex(agent._get_index_key("/repo", "src"), TTL_24_HOURS, record)
    agent.redis_async_client = _AsyncView(agent.redis_client)

    results = await agent._fallback_word_matching("auth", None, 10, "src")

    assert results == []
    # Issue #3290: word-matching path must mark NPU as NOT used
    assert agent.stats.npu_acceleration_used is False


# ---------------------------------------------------------------------------
# Tests: get_index_status NPU fields
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_index_status_exposes_npu_fields():
    """get_index_status must include npu_acceleration_used and last_search_device."""
    agent = _make_agent(npu_available=True)
    agent.stats.npu_acceleration_used = True

    with patch(
        "agents.npu_code_search_agent.fetch_index_status",
        new=AsyncMock(return_value=(5, {"python": 3}, 1, False)),
    ):
        agent.redis_async_client = MagicMock()
        agent._npu_by_source["src-a"] = True
        status = await agent.get_index_status("src-a")

    assert "npu_acceleration_used" in status
    assert "last_search_device" in status
    assert status["npu_acceleration_used"] is True
    assert status["last_search_device"] == "npu"


@pytest.mark.asyncio
async def test_get_index_status_last_device_cpu_when_not_npu():
    """last_search_device must be 'cpu' when npu_acceleration_used=False."""
    agent = _make_agent(npu_available=False)
    agent.stats.npu_acceleration_used = False

    with patch(
        "agents.npu_code_search_agent.fetch_index_status",
        new=AsyncMock(return_value=(0, {}, 0, False)),
    ):
        agent.redis_async_client = MagicMock()
        status = await agent.get_index_status("src-a")

    assert status["last_search_device"] == "cpu"


# ---------------------------------------------------------------------------
# Tests: declared_scopes (#16173, #15950)
# ---------------------------------------------------------------------------


def _request(action: str, payload: dict | None = None) -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        agent_type="npu_code_search",
        action=action,
        payload=payload or {},
    )


def test_index_directory_declares_a_scope():
    agent = _make_agent()
    scopes = agent.declared_scopes(_request("index_directory", {"directory": "/repo/src"}))
    assert len(scopes) == 1
    assert re.fullmatch(r"project:code-index-[0-9a-f]{16}", scopes[0])


def test_index_directory_without_a_directory_declares_nothing():
    agent = _make_agent()
    assert agent.declared_scopes(_request("index_directory", {})) == []


def test_search_code_declares_nothing():
    agent = _make_agent()
    assert agent.declared_scopes(_request("search_code", {"query": "foo"})) == []


def test_get_capabilities_declares_nothing():
    agent = _make_agent()
    assert agent.declared_scopes(_request("get_capabilities", {})) == []


def test_declared_scope_leaks_neither_a_path_separator_nor_the_directory():
    """The leak this design avoids: a raw path in the claim table (#15949)."""
    agent = _make_agent()
    directory = "/repo/internal/secret-project-name"
    (scope,) = agent.declared_scopes(_request("index_directory", {"directory": directory}))

    assert "/" not in scope
    assert "\\" not in scope
    assert directory not in scope
    assert "secret-project-name" not in scope


def test_two_runs_on_the_same_directory_declare_the_same_scope():
    """The one collision that matters -- must agree with `_get_index_key`."""
    agent = _make_agent()
    directory = "/repo/src"

    first = agent.declared_scopes(_request("index_directory", {"directory": directory}))
    second = agent.declared_scopes(_request("index_directory", {"directory": directory}))

    assert first == second
    assert first[0].removeprefix("project:code-index-") in agent._get_index_key(directory, "src")


# ---------------------------------------------------------------------------
# Tests: the index is keyed by source (#20402)
# ---------------------------------------------------------------------------


class _FakeRedis:
    """Just enough Redis for the index: strings, sets, lists and glob `keys`."""

    def __init__(self):
        self.data = {}

    def setex(self, key, ttl, value):
        self.data[key] = value

    def get(self, key):
        return self.data.get(key)

    def exists(self, key):
        return key in self.data

    def sadd(self, key, member):
        self.data.setdefault(key, set()).add(member)

    def lpush(self, key, value):
        self.data.setdefault(key, []).insert(0, value)

    def expire(self, key, ttl):
        pass

    def scard(self, key):
        return len(self.data.get(key, ()))

    def smembers(self, key):
        return set(self.data.get(key, ()))

    def delete(self, key):
        self.data.pop(key, None)

    def srem(self, key, member):
        self.data.get(key, set()).discard(member)

    def keys(self, pattern):
        import fnmatch

        return [k for k in self.data if fnmatch.fnmatchcase(k, pattern)]


class _AsyncView:
    """The async client over a ``_FakeRedis``: SCAN-style key walks and awaited ``scard``."""

    def __init__(self, fake):
        self.fake = fake

    async def scan_iter(self, match, count=None):
        for key in self.fake.keys(match):
            yield key

    async def scard(self, key):
        return self.fake.scard(key)

    async def delete(self, *keys):
        for key in keys:
            self.fake.delete(key)
        return len(keys)

    async def mget(self, keys):
        return [self.fake.get(key) for key in keys]


def _two_roots(tmp_path):
    """Two roots holding the SAME relative path `pkg/mod.py` with different content."""
    roots = {}
    for name in ("a", "b"):
        root = tmp_path / name
        (root / "pkg").mkdir(parents=True)
        (root / "pkg" / "mod.py").write_text(f"def only_in_{name}():\n    return '{name}'\n", encoding="utf-8")
        roots[name] = str(root)
    return roots


async def _index_both_roots(agent, roots):
    agent.redis_client = _FakeRedis()
    agent.redis_async_client = _AsyncView(agent.redis_client)
    agent._generate_and_store_embeddings = AsyncMock(return_value=0)
    identity = lambda path, allowed_roots=None: path  # noqa: E731 - tmp_path is outside the project roots
    with patch("agents.npu_code_search_agent.validate_path", identity):
        for source_id, root in (("src-a", roots["a"]), ("src-b", roots["b"])):
            await agent._index_file(f"{root}/pkg/mod.py", "pkg/mod.py", root, source_id)
    return identity


@pytest.mark.asyncio
async def test_two_roots_with_the_same_relative_path_are_both_retrievable(tmp_path):
    """The later index no longer overwrites the earlier file's entry (#20402 AC1)."""
    agent = _make_agent()
    roots = _two_roots(tmp_path)
    identity = await _index_both_roots(agent, roots)

    file_keys = sorted(agent.redis_client.keys("autobot:code:index:source_id:*:file:*"))
    assert file_keys == [
        f"autobot:code:index:source_id:src-a:file:{roots['a']}/pkg/mod.py",
        f"autobot:code:index:source_id:src-b:file:{roots['b']}/pkg/mod.py",
    ]
    with patch("agents.npu_code_search_agent.validate_path", identity):
        found_a = await agent._search_exact("only_in_a", None, 10, "src-a")
        found_b = await agent._search_exact("only_in_b", None, 10, "src-b")
    assert [r.file_path for r in found_a] == [f"{roots['a']}/pkg/mod.py"]
    assert [r.file_path for r in found_b] == [f"{roots['b']}/pkg/mod.py"]


@pytest.mark.asyncio
async def test_search_is_limited_to_one_source(tmp_path):
    """A source's search never returns another source's file, for every file-scanning search type (#20402 AC2)."""
    agent = _make_agent()
    identity = await _index_both_roots(agent, _two_roots(tmp_path))

    with patch("agents.npu_code_search_agent.validate_path", identity):
        assert await agent._search_exact("only_in_b", None, 10, "src-a") == []
        only_b = {"b": ScanPattern(re.compile("only_in_b")), "a": ScanPattern(re.compile("only_in_a"))}
        scanned = await scan_patterns(agent, "src-a", only_b)
        assert await agent._fallback_word_matching("only_in_b", None, 10, "src-a") == []
        assert scanned.hits["b"] == [] and len(scanned.hits["a"]) == 1


@pytest.mark.asyncio
async def test_a_search_or_index_without_a_source_is_refused_not_unscoped():
    agent = _make_agent()
    with pytest.raises(ValueError):
        await agent.search_code("q", search_type="exact")
    with pytest.raises(ValueError):
        await agent.index_codebase("/repo")
    with pytest.raises(ValueError):
        agent._get_index_key("/repo", "bad:id")


def test_the_same_root_under_two_sources_has_two_index_keys():
    agent = _make_agent()
    assert agent._get_index_key("/repo", "src-a") != agent._get_index_key("/repo", "src-b")


@pytest.mark.asyncio
async def test_get_index_status_scopes_its_key_patterns_to_one_source():
    """The index status counts ONE source's keys; there is no cross-source aggregate (#20402)."""
    agent = _make_agent(npu_available=False)
    seen = []

    async def scan_iter(match, count=None):
        seen.append(match)
        return
        yield  # an async generator that finds nothing

    agent.redis_async_client = MagicMock(scan_iter=scan_iter)
    await agent.get_index_status("src-a")
    patterns = seen
    assert any("src-a" in p for p in patterns if "file:" in p or "language:" in p)
    assert not any("source_id:*" in p for p in patterns)
    assert all("src-a" in p for p in patterns)  # the search-cache count is the source's own too
    with pytest.raises(TypeError):
        await agent.get_index_status()


@pytest.mark.asyncio
async def test_concurrent_index_runs_of_one_source_walk_the_tree_once(tmp_path):
    """#20402: parallel REAL index_codebase calls of one source walk once; the rest see already_indexed."""
    agent = _make_agent()
    agent.redis_client = _FakeRedis()
    agent.redis_async_client = _AsyncView(agent.redis_client)
    roots = _two_roots(tmp_path)
    walks = []
    real_walk = agent._index_tree

    async def counting_walk(root_path, errors, source_id):
        walks.append((root_path, source_id))
        await asyncio.sleep(0.01)
        return await real_walk(root_path, errors, source_id)

    agent._index_tree = counting_walk
    agent._generate_and_store_embeddings = AsyncMock(return_value=0)
    identity = lambda path, allowed_roots=None: path  # noqa: E731 - tmp_path is outside the project roots
    with patch("agents.npu_code_search_agent.validate_path", identity):
        same = await asyncio.gather(*(agent.index_codebase(roots["a"], source_id="src-a") for _ in range(5)))
        other = await agent.index_codebase(roots["b"], source_id="src-b")

    assert sorted(r["status"] for r in same) == ["already_indexed"] * 4 + ["success"]
    assert walks == [(roots["a"], "src-a"), (roots["b"], "src-b")]
    assert other["status"] == "success"


def test_cache_keys_do_not_run_fields_together_across_sources():
    """(java, scriptsrc) and (javascript, src) concatenate to the same text; their keys must differ (#20402)."""
    agent = _make_agent()
    first = agent._get_search_cache_key("q", "exact", "java", "scriptsrc")
    second = agent._get_search_cache_key("q", "exact", "javascript", "src")
    assert first != second
    assert first == agent._get_search_cache_key("q", "exact", "java", "scriptsrc")


@pytest.mark.asyncio
async def test_a_cached_search_of_one_source_is_never_served_to_another():
    agent = _make_agent()
    agent.redis_client = _FakeRedis()
    agent._execute_search_by_type = AsyncMock(
        side_effect=lambda q, t, lang, n, sid, who: [_make_code_result(f"{sid}.py")]
    )
    await agent.search_code("q", "exact", "java", source_id="scriptsrc")
    served = await agent.search_code("q", "exact", "javascript", source_id="src")
    assert [r.file_path for r in served] == ["src.py"]


@pytest.mark.asyncio
async def test_index_status_reports_only_its_own_sources_cache_and_device():
    agent = _make_agent()
    agent.redis_client = _FakeRedis()
    agent.redis_async_client = _AsyncView(agent.redis_client)

    async def run(q, t, lang, n, sid, who):
        agent.stats.npu_acceleration_used = sid == "src-a"
        return []

    agent._execute_search_by_type = run
    await agent.search_code("q", "exact", source_id="src-b")
    assert (await agent.get_index_status("src-a"))["cache_keys"] == 0  # b's cached search is not a's
    await agent.search_code("q", "exact", source_id="src-a")
    await agent.search_code("other", "exact", source_id="src-b")  # the CPU search that ran last
    status = await agent.get_index_status("src-a")
    assert (status["cache_keys"], status["last_search_device"]) == (1, "npu")
    assert (await agent.get_index_status("src-b"))["last_search_device"] == "cpu"


def _knowledge_base_engine(documents):
    """A search engine that honours the ``source_id`` where-filter and returns everything when given none."""

    async def search(query, similarity_top_k, filters, enable_npu_acceleration, principal):
        conditions = (filters or {}).get("$and", [filters or {}])
        wanted = next((c["source_id"] for c in conditions if "source_id" in c), None)
        hits = [path for source, path in documents if wanted is None or source == wanted]
        return hits, MagicMock(total_search_time_ms=1.0, device_used="knowledge_base")

    return MagicMock(search=search)


@pytest.mark.asyncio
@pytest.mark.parametrize("language", [None, "python"])
async def test_a_scoped_search_on_the_fallback_tier_never_returns_another_sources_results(language):
    """The general-KB tier is limited to the source; it cannot hand back another source's hits (#20402)."""
    agent = _make_agent()
    agent._search_code_embeddings = AsyncMock(side_effect=RuntimeError("code index down"))
    agent._ensure_search_engine_initialized = AsyncMock()
    agent.npu_search_engine = _knowledge_base_engine([("src-a", "a.py"), ("src-b", "b.py")])
    agent._convert_npu_result = AsyncMock(side_effect=lambda path: _make_code_result(path))
    with patch("agents.npu_code_search_agent.raise_if_embedding_refused"):
        found = await agent._search_semantic("q", language, 10, "src-a")
    assert [r.file_path for r in found] == ["a.py"]


@pytest.mark.asyncio
async def test_embeddings_are_stored_under_the_path_the_exact_search_returns(tmp_path):
    """Hybrid search merges on (file_path, line): both halves must name a file the same way (#20402)."""
    agent = _make_agent()
    agent.redis_client = _FakeRedis()
    agent._generate_and_store_embeddings = AsyncMock(return_value=0)
    root = _two_roots(tmp_path)["a"]
    with patch("agents.npu_code_search_agent.validate_path", lambda path, allowed_roots=None: path):
        await agent._index_file(f"{root}/pkg/mod.py", "pkg/mod.py", root, "src-a")
    assert agent._generate_and_store_embeddings.call_args.args[1] == f"{root}/pkg/mod.py"
