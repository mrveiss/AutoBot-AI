# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#11820: GET /code-sync/status must surface deployed-vs-source drift for
co-located managed components (stale_components) so it never reads "up to date"
while a managed component is stale. Tests the _compute_stale_components helper:
detection, TTL caching, and defensive per-component isolation."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_BACKEND_ROOT))

import ast  # noqa: E402
import time  # noqa: E402
import types  # noqa: E402
from unittest.mock import AsyncMock, MagicMock  # noqa: E402

# Same shims as test_sync_status_outdated_signal.py: stub the conflicting
# multipart package and swap benign dicts in for MagicMock schema names so
# api.code_sync imports under the conftest stub regime.
_MP_KEYS = ("multipart", "multipart.multipart")
_MP_SAVED = {_k: sys.modules[_k] for _k in _MP_KEYS if _k in sys.modules}
if "multipart" in sys.modules and not hasattr(sys.modules["multipart"], "multipart"):
    sys.modules.pop("multipart", None)
_mp_stub = types.ModuleType("multipart")
_mp_stub.multipart = types.ModuleType("multipart.multipart")  # type: ignore[attr-defined]
sys.modules.setdefault("multipart", _mp_stub)
sys.modules.setdefault("multipart.multipart", _mp_stub.multipart)  # type: ignore[attr-defined]

_code_sync_src = (_BACKEND_ROOT / "api" / "code_sync.py").read_text(encoding="utf-8")
_SCHEMA_NAMES = tuple(
    sorted(
        alias.name
        for node in ast.walk(ast.parse(_code_sync_src))
        if isinstance(node, ast.ImportFrom) and node.module == "models.schemas"
        for alias in node.names
    )
)
_schemas_stub = sys.modules.get("models.schemas")
if isinstance(_schemas_stub, MagicMock):
    for _name in _SCHEMA_NAMES:
        setattr(_schemas_stub, _name, dict)

# The stub is needed only while api.code_sync imports; afterwards the module object is cached. Take the
# keys back out in the same try/finally and put back what was there, so nothing leaks past this file.
# The shared helper installs the Pydantic schema stand-ins (the module is cached, so a bare import here
# would pin dict schema types for every later file); the multipart stub above is still needed for it.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _code_sync_import import import_code_sync  # noqa: E402

try:
    import_code_sync()
finally:
    for _k in _MP_KEYS:
        sys.modules.pop(_k, None)
    sys.modules.update(_MP_SAVED)


def _real_cache_class():
    """The conftest stubs ``services.*``; the cache under test here must be the real one (#20250)."""
    path = _BACKEND_ROOT / "services" / "single_flight_cache.py"
    spec = importlib.util.spec_from_file_location("single_flight_cache_for_11820", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.SingleFlightCache


def _reset_cache(cs) -> None:
    cs._stale_components_cache = _real_cache_class()(cs._STALE_COMPONENTS_TTL_SECONDS, 30)


async def test_flags_only_drifted_deployed_components(monkeypatch, tmp_path):
    import api.code_sync as cs

    _reset_cache(cs)
    monkeypatch.setattr(cs, "ALLOWED_COMPONENTS", {"autobot-slm-backend", "autobot_shared"})
    monkeypatch.setattr(cs, "VISIBILITY_COMPONENTS", {"autobot-slm-backend", "autobot_shared"})
    monkeypatch.setattr(cs, "get_live_dir", lambda c: str(tmp_path))  # exists → checked
    monkeypatch.setattr(cs, "get_default_source_dir", lambda c: str(tmp_path))

    def fake_report(src, dep, comp):
        return {"drifted_files": ["x.py"] if comp == "autobot_shared" else [], "total_compared": 1}

    monkeypatch.setattr(cs, "build_drift_report", fake_report)

    assert await cs._compute_stale_components() == ["autobot_shared"]


async def test_skips_components_not_deployed_here(monkeypatch):
    import api.code_sync as cs

    _reset_cache(cs)
    monkeypatch.setattr(cs, "ALLOWED_COMPONENTS", {"autobot-backend"})
    monkeypatch.setattr(cs, "VISIBILITY_COMPONENTS", {"autobot-backend"})
    monkeypatch.setattr(cs, "get_live_dir", lambda c: "/nonexistent/deployed/dir")

    def _boom(*_a, **_k):  # must never be called when the dir is absent
        raise AssertionError("build_drift_report called for a non-deployed component")

    monkeypatch.setattr(cs, "build_drift_report", _boom)

    assert await cs._compute_stale_components() == []


async def test_result_is_ttl_cached(monkeypatch, tmp_path):
    import api.code_sync as cs

    _reset_cache(cs)
    monkeypatch.setattr(cs, "ALLOWED_COMPONENTS", {"autobot_shared"})
    monkeypatch.setattr(cs, "VISIBILITY_COMPONENTS", {"autobot_shared"})
    monkeypatch.setattr(cs, "get_live_dir", lambda c: str(tmp_path))
    monkeypatch.setattr(cs, "get_default_source_dir", lambda c: str(tmp_path))
    monkeypatch.setattr(cs, "build_drift_report", lambda *a: {"drifted_files": ["x"], "total_compared": 1})

    first = await cs._compute_stale_components()
    assert first == ["autobot_shared"]

    # Within the TTL the cached value is returned even though the checker now
    # reports clean — proving /status is not re-checksumming on every poll.
    monkeypatch.setattr(cs, "build_drift_report", lambda *a: {"drifted_files": [], "total_compared": 1})
    assert await cs._compute_stale_components() == ["autobot_shared"]


async def test_failing_component_is_isolated(monkeypatch, tmp_path):
    import api.code_sync as cs

    _reset_cache(cs)
    monkeypatch.setattr(cs, "ALLOWED_COMPONENTS", {"autobot-slm-backend", "autobot_shared"})
    monkeypatch.setattr(cs, "VISIBILITY_COMPONENTS", {"autobot-slm-backend", "autobot_shared"})
    monkeypatch.setattr(cs, "get_live_dir", lambda c: str(tmp_path))
    monkeypatch.setattr(cs, "get_default_source_dir", lambda c: str(tmp_path))

    def flaky(src, dep, comp):
        if comp == "autobot-slm-backend":
            raise RuntimeError("checksum walk exploded")
        return {"drifted_files": ["y.py"], "total_compared": 1}

    monkeypatch.setattr(cs, "build_drift_report", flaky)

    # The exploding component is skipped, the healthy one still surfaces.
    assert await cs._compute_stale_components() == ["autobot_shared"]


async def test_pull_invalidates_stale_components_cache(monkeypatch, tmp_path):
    """#12451: POST /code-sync/pull must bust the TTL cache so the very next
    GET /status recomputes drift, instead of serving the pre-pull snapshot
    for up to _STALE_COMPONENTS_TTL_SECONDS."""
    import api.code_sync as cs

    monkeypatch.setattr(cs, "ALLOWED_COMPONENTS", {"autobot_shared"})
    monkeypatch.setattr(cs, "VISIBILITY_COMPONENTS", {"autobot_shared"})
    monkeypatch.setattr(cs, "get_live_dir", lambda c: str(tmp_path))
    monkeypatch.setattr(cs, "get_default_source_dir", lambda c: str(tmp_path))
    monkeypatch.setattr(cs, "build_drift_report", lambda *a: {"drifted_files": ["x"], "total_compared": 1})

    # Seed the cache with a fresh "clean" snapshot — the exact pre-pull state
    # that must NOT survive a successful pull, since the pull is what
    # introduced the drift.
    _reset_cache(cs)
    cs._stale_components_cache._refreshed_at = time.monotonic()
    cs._stale_components_cache._value = []

    class _FakeOrchestrator:
        async def pull_from_source(self, wait_s=None):
            return True, "ok", "deadbeef"

    monkeypatch.setattr(cs, "get_sync_orchestrator", lambda: _FakeOrchestrator())
    monkeypatch.setattr(cs, "_update_version_setting", AsyncMock(return_value=None))

    fake_db = MagicMock()
    fake_db.commit = AsyncMock()

    result = await cs.pull_from_source(db=fake_db, _={"user": "test"})
    assert result["success"] is True

    # Cache is busted (expired), not eagerly recomputed — pull() stays fast
    # and the next /status call pays the recompute cost exactly once.
    assert cs._stale_components_cache._refreshed_at is None

    # The next status-path read is a cache MISS: it recomputes and reports
    # the real (drifted) state instead of the stale cached "clean" list.
    assert await cs._compute_stale_components() == ["autobot_shared"]


async def test_status_read_alone_never_busts_cache(monkeypatch, tmp_path):
    """No thundering herd: a plain GET /status (no pull) must keep serving
    the cached value within the TTL, never re-walking on every poll."""
    import api.code_sync as cs

    _reset_cache(cs)
    monkeypatch.setattr(cs, "ALLOWED_COMPONENTS", {"autobot_shared"})
    monkeypatch.setattr(cs, "VISIBILITY_COMPONENTS", {"autobot_shared"})
    monkeypatch.setattr(cs, "get_live_dir", lambda c: str(tmp_path))
    monkeypatch.setattr(cs, "get_default_source_dir", lambda c: str(tmp_path))
    monkeypatch.setattr(cs, "build_drift_report", lambda *a: {"drifted_files": ["x"], "total_compared": 1})

    first = await cs._compute_stale_components()
    assert first == ["autobot_shared"]
    ts_after_first = cs._stale_components_cache._refreshed_at

    monkeypatch.setattr(cs, "build_drift_report", lambda *a: {"drifted_files": [], "total_compared": 1})
    second = await cs._compute_stale_components()
    assert second == ["autobot_shared"]  # still cached, not re-walked
    assert cs._stale_components_cache._refreshed_at == ts_after_first


async def test_extended_scan_covers_ai_stack_with_correct_path_map(monkeypatch, tmp_path):
    """#12450: VISIBILITY_COMPONENTS extends the _compute_stale_components
    scan beyond the 5 resolve-capable ALLOWED_COMPONENTS to also report
    drift for the read-only extras (ai-stack, npu-worker, browser-worker,
    slm-agent, plugins). Simulates the ai-stack nonstandard layout (source
    nested under autobot-infrastructure/..., deployed flat after
    --strip-components=4 — ansible/playbooks/update-all-nodes.yml ~135-141,
    ~1060-1064) with real tmp_path directories and asserts
    _compute_stale_components resolves the EXACT path pair for the
    component before reporting it stale — proving both scan coverage and
    path-map correctness. (get_default_source_dir/get_live_dir's
    own nonstandard-path-map logic is covered directly by
    TestNonstandardComponentPathMap in services/drift_checker_test.py.)"""
    import api.code_sync as cs

    _reset_cache(cs)

    # Mirrors the real ai-stack layout: source nested under
    # autobot-infrastructure/..., deployed flat at <root>/autobot-ai-stack.
    ai_stack_src = tmp_path / "repo" / "autobot-infrastructure" / "shared" / "docker" / "ai-stack"
    ai_stack_src.mkdir(parents=True)
    ai_stack_dep = tmp_path / "opt" / "autobot" / "autobot-ai-stack"
    ai_stack_dep.mkdir(parents=True)
    expected_paths = {"autobot-ai-stack": (str(ai_stack_src), str(ai_stack_dep))}

    def fake_source_dir(component):
        return expected_paths[component][0]

    def fake_deployed_dir(component):
        return expected_paths[component][1]

    def fake_report(src, dep, comp):
        # Only reports drift when called with the exact path-map pair above —
        # proving _compute_stale_components resolved the correct nonstandard
        # source/deployed paths for a newly-covered component, not a naive
        # code_source/<name> guess.
        assert (src, dep) == expected_paths[comp]
        return {"drifted_files": ["ai_api_server.py"], "total_compared": 1}

    monkeypatch.setattr(cs, "ALLOWED_COMPONENTS", frozenset())
    monkeypatch.setattr(cs, "VISIBILITY_COMPONENTS", frozenset({"autobot-ai-stack"}))
    monkeypatch.setattr(cs, "get_default_source_dir", fake_source_dir)
    monkeypatch.setattr(cs, "get_live_dir", fake_deployed_dir)
    monkeypatch.setattr(cs, "build_drift_report", fake_report)

    stale = await cs._compute_stale_components()
    assert stale == ["autobot-ai-stack"]
