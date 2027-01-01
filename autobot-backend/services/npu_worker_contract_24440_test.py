# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend and the two NPU workers agree on loading a model and on who takes which task (#24440)."""

from unittest.mock import AsyncMock, patch

import pytest

import npu_integration  # registers how a request to a worker is signed
from autobot_shared.npu import NPUWorkerPool, worker_requests
from autobot_shared.npu.integration import WorkerState
from services import npu_worker_pairing, npu_worker_routing
from services.npu_client import NPUClient
from testkit.npu_worker_http import (
    LetterManager,
    WorkerHttp,
    container_worker,
    windows_worker,
    windows_worker_modules,
)

_MODEL = "nomic-embed-text"
_KEY = "x" * 64
_URL = "http://worker"
_SEARCHES = "http://searches"
_WRITES = "http://writes"


@pytest.fixture(autouse=True)
def _nothing_remembered(monkeypatch):
    monkeypatch.setattr(worker_requests, "_task_types", {})


def _client(app) -> tuple[npu_integration.NPUWorkerClient, WorkerHttp]:
    http = WorkerHttp(app)
    client = npu_integration.NPUWorkerClient(_URL)
    client._http_client = http
    return client, http


def _posted(http: WorkerHttp) -> list[str]:
    return [path for method, path, _ in http.calls if method == "POST"]


@pytest.fixture
def _in_the_windows_worker(monkeypatch):
    """The installed worker's modules, its service key in place, and the same key in the backend's store."""
    with windows_worker_modules().active():
        guard = windows_worker_modules()["worker_caller_auth"]
        monkeypatch.setattr(guard, "load_service_credentials", lambda _config: ("npu-worker", _KEY))
        monkeypatch.setattr(npu_worker_pairing, "_npu_worker_key", AsyncMock(return_value=_KEY))
        yield


async def test_the_windows_worker_takes_a_signed_load_with_its_setting(_in_the_windows_worker):
    worker = windows_worker(LetterManager())
    client, _ = _client(worker.app)

    answer = await client.load_model(_MODEL, model_settings={"optimization_level": "speed"})

    assert answer == {"status": "success", "model_id": _MODEL, "mock": False}
    assert worker.loaded_models[_MODEL]["optimization_level"] == "speed"


async def test_the_windows_worker_refuses_a_setting_it_cannot_apply(_in_the_windows_worker):
    worker = windows_worker(LetterManager())
    client, _ = _client(worker.app)

    answer = await client.load_model(_MODEL, model_settings={"model_path": "somewhere"})

    assert answer["success"] is False
    assert worker.loaded_models == {}


async def test_a_load_signed_with_another_key_is_refused(monkeypatch, _in_the_windows_worker):
    monkeypatch.setattr(npu_worker_pairing, "_npu_worker_key", AsyncMock(return_value="y" * 64))
    worker = windows_worker(LetterManager())
    client, http = _client(worker.app)

    assert (await client.load_model(_MODEL))["success"] is False
    assert http.calls[-1] == ("POST", "/models/load", 401)


async def test_the_container_worker_hands_the_settings_to_the_code_that_loads(monkeypatch, tmp_path):
    server, _ = container_worker(monkeypatch, tmp_path)
    client, _ = _client(server.app)

    answer = await client.load_model(_MODEL, model_settings={"model_path": "somewhere"})

    assert answer == {"status": "success", "model_id": _MODEL}
    assert server.model_manager.loaded_models[_MODEL]["config"] == {"model_path": "somewhere"}


@pytest.mark.parametrize("task", ["text_analysis", "knowledge_processing"])
async def test_a_text_task_is_not_sent_to_the_windows_worker(_in_the_windows_worker, task):
    worker = windows_worker(LetterManager())
    client, http = _client(worker.app)

    answer = await client.offload_heavy_processing(task, {"text": "a"})

    assert answer == worker_requests.not_taken(task)
    assert _posted(http) == []
    assert (await client.check_health())["task_types"] == [worker_requests.EMBED, worker_requests.SEARCH]


async def test_a_batch_of_texts_is_not_sent_to_the_container_worker(monkeypatch, tmp_path):
    server, _ = container_worker(monkeypatch, tmp_path)
    client, http = _client(server.app)

    answer = await client.offload_heavy_processing("embedding_batch", {"texts": ["a"]})

    assert answer == worker_requests.not_taken("embedding_batch")
    assert _posted(http) == []
    assert (await client.check_health())["task_types"] == [worker_requests.GENERATE]


def _listed() -> None:
    worker_requests.remember_task_types(_SEARCHES, {"task_types": [worker_requests.EMBED, worker_requests.SEARCH]})
    worker_requests.remember_task_types(_WRITES, {"task_types": [worker_requests.GENERATE]})


def _pool(tmp_path, *urls: str) -> NPUWorkerPool:
    pool = NPUWorkerPool(config_path=tmp_path / "none.yaml")
    for url in urls:
        client = AsyncMock(npu_endpoint=url)
        client.offload_heavy_processing = AsyncMock(return_value={"success": True, "url": url})
        pool.workers[url] = WorkerState(worker_id=url, client=client)
    return pool


async def test_the_pool_picks_a_worker_that_takes_the_task(tmp_path):
    _listed()
    pool = _pool(tmp_path, _SEARCHES, _WRITES)

    assert (await pool.execute_task("text_analysis", {}))["url"] == _WRITES
    assert (await pool.execute_task("embedding_batch", {}))["url"] == _SEARCHES


async def test_the_pool_says_when_no_worker_takes_the_task(tmp_path):
    _listed()
    pool = _pool(tmp_path, _SEARCHES)

    assert await pool.execute_task("text_analysis", {}) == worker_requests.not_taken("text_analysis")
    assert pool.workers[_SEARCHES].total_requests == 0


@pytest.mark.parametrize("urls", [[_WRITES, _SEARCHES], [_WRITES]], ids=["another-does", "none-does"])
async def test_an_accelerator_request_goes_only_to_a_worker_that_takes_it(urls):
    _listed()
    post = AsyncMock(return_value={"mock": False})
    request = {"task_type": worker_requests.SEARCH}

    with (
        patch.object(npu_worker_routing, "npu_worker_urls", AsyncMock(return_value=urls)),
        patch.object(npu_worker_routing, "_post_inference", post),
    ):
        if _SEARCHES in urls:
            await npu_worker_routing.post_inference_with_failover(_SEARCHES, request, 5)
        else:
            with pytest.raises(RuntimeError, match="No NPU worker takes semantic_search"):
                await npu_worker_routing.post_inference_with_failover(_WRITES, request, 5)

    assert [call.args[0] for call in post.await_args_list] == [url for url in urls if url == _SEARCHES]


async def test_embeddings_are_not_asked_of_a_worker_that_makes_none():
    _listed()
    client = NPUClient()
    client._worker_urls = AsyncMock(return_value=[_WRITES, _SEARCHES])
    client._embed_on_worker = AsyncMock(return_value=None)

    await client.generate_embeddings(["a"])

    assert [call.args[0] for call in client._embed_on_worker.await_args_list] == [_SEARCHES]


def test_a_worker_that_lists_nothing_is_sent_what_it_was_sent():
    worker_requests.remember_task_types(_URL, {"status": "healthy"})

    assert worker_requests.worker_takes(_URL, "text_analysis")
