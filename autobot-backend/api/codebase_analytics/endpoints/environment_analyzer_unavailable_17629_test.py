# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The environment analyzer loads, and an analyzer that cannot be made is a stated failure (#17629).

It was loaded by file path without being put in ``sys.modules``, where ``@dataclass`` looks up a module
with postponed annotations: every load failed with ``'NoneType' object has no attribute '__dict__'``.
"""

import asyncio
import json
from unittest.mock import patch

import pytest

from api.codebase_analytics.endpoints import environment

_ENGINE = "code_analysis.src.env_analyzer"


def test_the_analyzer_loads():
    analyzer = environment._get_environment_analyzer()

    assert type(analyzer).__name__ == "EnvironmentAnalyzer"
    assert type(analyzer).__module__ == _ENGINE


@pytest.mark.asyncio
async def test_an_analyzer_that_cannot_be_imported_is_said_to_the_caller():
    with patch.dict("sys.modules", {_ENGINE: None}):  # None in sys.modules: the import raises ImportError
        response = await environment._fetch_live_env_recommendations("/secret/checkout", "src1")

    body = json.loads(response.body)
    assert response.status_code == 503
    assert body["status"] == "error"
    assert body["message"] == environment._UNAVAILABLE_MESSAGES[environment._AnalyzerNotImportable]
    assert "could not be imported" in body["message"]
    assert _ENGINE not in body["message"]  # the log names it; no exception text reaches the caller


@pytest.mark.asyncio
async def test_a_failing_constructor_is_said_apart_and_its_text_kept_out():
    with patch(f"{_ENGINE}.EnvironmentAnalyzer", side_effect=OSError("/secret/path is gone")):
        response = await environment._fetch_live_env_recommendations("/secret/checkout", "src1")

    message = json.loads(response.body)["message"]
    assert response.status_code == 503
    assert message == environment._UNAVAILABLE_MESSAGES[environment._AnalyzerUnavailable]
    assert "failed to start" in message
    assert "/secret" not in message


@pytest.mark.asyncio
async def test_the_scan_lets_other_work_run_between_files(tmp_path, monkeypatch):
    for name in ("a.py", "b.py", "c.py"):
        await asyncio.to_thread((tmp_path / name).write_text, "x = 1\n", encoding="utf-8")
    analyzer = environment._get_environment_analyzer()
    seen: list[str] = []

    async def scan(file_path):
        seen.append("file")
        asyncio.get_running_loop().call_soon(seen.append, "other work")
        return []

    monkeypatch.setattr(analyzer, "_scan_file_for_hardcoded_values", scan)

    await analyzer._scan_for_hardcoded_values(str(tmp_path), ["*.py"])

    assert seen == ["file", "other work"] * 3


@pytest.mark.asyncio
async def test_two_projects_do_not_share_or_clear_each_others_stored_results(tmp_path):
    stored: dict[str, str] = {}

    class Store:
        async def setex(self, key, _ttl, value):
            stored[key] = value

        async def get(self, key):
            return stored.get(key)

        async def delete(self, *keys):
            for key in keys:
                stored.pop(key, None)

    analyzer = type(environment._get_environment_analyzer())(Store())
    one, two = str(tmp_path / "one"), str(tmp_path / "two")
    await analyzer._cache_results({"total_hardcoded_values": 1}, one)
    await analyzer._cache_results({"total_hardcoded_values": 2}, two)
    await analyzer._clear_cache(one)

    assert await analyzer.get_cached_results(one) is None
    assert await analyzer.get_cached_results(two) == {"total_hardcoded_values": 2}
