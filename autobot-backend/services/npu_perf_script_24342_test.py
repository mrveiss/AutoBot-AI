# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The NPU performance script asks the Windows worker in the form its routes take (#24342).

The worker's real routes and inference answer the script's own requests; no socket is opened.
"""

import importlib.util
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from autobot_shared.paths import project_root
from testkit.npu_worker_http import LetterManager, windows_worker, windows_worker_modules

_SCRIPT = project_root() / "autobot-infrastructure" / "shared" / "scripts" / "analysis" / "npu_perf_http.py"


@pytest.fixture(autouse=True)
def _in_the_worker():
    with windows_worker_modules().active():
        yield


@pytest.fixture
def script(monkeypatch):
    spec = importlib.util.spec_from_file_location("npu_perf_http_24342", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "assert_egress_policy", AsyncMock())  # it would look the host name up
    return module


def _probes(script):
    probes = script.NPUHttpProbes()
    probes.npu_worker_url = "http://worker"
    return probes


def _session_into(worker):
    """What the script uses of an aiohttp session, answered by *worker*."""

    @asynccontextmanager
    async def _post(url, *, json, params, allow_redirects):
        transport = httpx.ASGITransport(app=worker.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, follow_redirects=allow_redirects) as client:
            response = await client.post(url, json=json, params=params)
        yield SimpleNamespace(status=response.status_code, json=AsyncMock(side_effect=response.json))

    return SimpleNamespace(post=_post)


async def test_every_request_of_the_script_is_answered_by_the_worker(script):
    probes, session = _probes(script), _session_into(windows_worker(LetterManager()))

    embedded = await probes._test_npu_embedding_generation(session)
    searched = await probes._test_npu_semantic_search(session)

    assert [run.get("error") for run in embedded["single_embeddings"]] == [None, None, None]
    assert {run["embedding_dimension"] for run in embedded["single_embeddings"]} == {3}
    assert [run["texts_processed"] for run in embedded["batch_embeddings"].values()] == [5, 10, 25]
    assert [run["documents_searched"] for run in searched["search_tests"]] == [5, 5, 5]
    assert searched["performance_metrics"]["success_rate"] == 100


async def test_a_simulated_answer_is_not_recorded_as_a_measurement(script):
    probes, session = _probes(script), _session_into(windows_worker())

    embedded = await probes._test_npu_embedding_generation(session)
    searched = await probes._test_npu_semantic_search(session)

    runs = [*embedded["single_embeddings"], *embedded["batch_embeddings"].values()]
    assert {(run["success"], run["error"]) for run in runs} == {(False, script._MADE_UP)}
    assert embedded["performance_metrics"] == {}
    assert searched == {"search_tests": [], "performance_metrics": {}, "error": script._MADE_UP}
