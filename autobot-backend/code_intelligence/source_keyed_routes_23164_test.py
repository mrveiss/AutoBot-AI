# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Real scanners behind the source-keyed analyze routes: each source reports only its own file (#23164).

Lives here, not under ``api/``, because this directory's conftest is what real-loads the scanners.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from api.schemas_code_findings import CodeIntelPerformanceFinding, CodeIntelRedisOptimization, CodeIntelSecurityFinding
from code_intelligence.performance_analyzer import PerformanceAnalyzer
from code_intelligence.redis_optimizer import RedisOptimizer
from code_intelligence.security import SecurityAnalyzer

_PREFIX = "/real-scan-test"

# One file that each of the three scanners has something to say about.
_SOURCE_FILE = """import os


def run(redis_client, cmd, keys, rows):
    os.system(f"ls {cmd}")
    for key in keys:
        redis_client.get(key)
    for a in rows:
        for b in rows:
            for c in rows:
                print(a, b, c)
"""

# route, the response key holding the findings, its schema
_ROUTES = (
    ("security/analyze", "findings", CodeIntelSecurityFinding),
    ("performance/analyze", "findings", CodeIntelPerformanceFinding),
    ("redis/analyze", "optimizations", CodeIntelRedisOptimization),
)


async def _scan_here(analyzer, directory=None):
    return analyzer.analyze_directory(directory)


async def _call_here(cls, init_kwargs, method, *args, **kwargs):
    return getattr(cls(**init_kwargs), method)(*args, **kwargs)


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import api.code_intelligence as mod
    from api.codebase_analytics.endpoints.shared import require_source_access
    from auth_middleware import check_admin_permission

    app = FastAPI()
    app.include_router(mod.router, prefix=_PREFIX)
    app.dependency_overrides[check_admin_permission] = lambda: True
    app.dependency_overrides[require_source_access] = lambda: None
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("route,key,schema", _ROUTES, ids=[r[0] for r in _ROUTES])
def test_each_source_reports_its_own_id_and_only_its_own_file(route, key, schema, tmp_path):
    import api.code_intelligence as mod
    from api.codebase_analytics.endpoints import shared

    client = _client()
    for source_id, filename in (("src-a", "only_in_a.py"), ("src-b", "only_in_b.py")):
        root = tmp_path / source_id
        root.mkdir()
        (root / filename).write_text(_SOURCE_FILE, encoding="utf-8")
        with (
            patch.object(shared, "resolve_source_root", AsyncMock(return_value=root)),
            patch.object(mod, "SecurityAnalyzer", SecurityAnalyzer),
            patch.object(mod, "PerformanceAnalyzer", PerformanceAnalyzer),
            patch.object(mod, "RedisOptimizer", RedisOptimizer),
            patch.object(mod, "run_directory_scan", _scan_here),
            patch.object(mod, "run_isolated", _call_here),
        ):
            response = client.post(f"{_PREFIX}/{route}", params={"source_id": source_id}, json={})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["source_id"] == source_id
        assert body[key], "the real scanner found nothing, so the file set proves nothing"
        assert {Path(found["file_path"]).name for found in body[key]} == {filename}
        assert set(body[key][0]) == set(schema.model_fields)


def test_the_security_score_task_names_the_source_and_not_the_server_path(tmp_path):
    from tasks import analytics_tasks

    (tmp_path / "one.py").write_text(_SOURCE_FILE, encoding="utf-8")
    with (
        patch.object(analytics_tasks, "_progress"),
        patch("code_intelligence.security.SecurityAnalyzer", SecurityAnalyzer),
    ):
        result = analytics_tasks.run_security_analysis.run(str(tmp_path), "src-a")["result"]

    assert result["source_id"] == "src-a"
    assert "path" not in result
    assert result["files_analyzed"] == 1
