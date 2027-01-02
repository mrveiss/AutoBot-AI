# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend and the two NPU workers agree on loading a model and on who takes which task (#24440)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import npu_integration  # registers how a request to a worker is signed
from autobot_shared.npu import NPUWorkerPool, worker_requests
from autobot_shared.npu.integration import WorkerState
from models.npu_models import WorkerStatus
from services import load_balancer, npu_worker_pairing, npu_worker_routing
from services.npu_client import NPUClient
from testkit.npu_worker_http import (
    LetterManager,
    WorkerHttp,
    add_model_file,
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


async def test_the_windows_worker_takes_a_signed_load(_in_the_windows_worker):
    worker = windows_worker(LetterManager())
    client, _ = _client(worker.app)

    assert await client.load_model(_MODEL) == {"status": "success", "model_id": _MODEL, "mock": False}
    assert _MODEL in worker.loaded_models


@pytest.mark.parametrize("setting", ["optimization_level", "model_path"])
async def test_the_windows_worker_applies_no_setting_and_says_so(_in_the_windows_worker, setting):
    worker = windows_worker(LetterManager())
    client, http = _client(worker.app)

    answer = await client.load_model(_MODEL, model_settings={setting: "speed"})

    assert answer == {"success": False, "error": f"body.model_config.{setting}: Extra inputs are not permitted"}
    assert http.calls[-1] == ("POST", "/models/load", 422)
    assert worker.loaded_models == {}  # the code that loads was not reached


async def test_a_load_signed_with_another_key_is_refused(monkeypatch, _in_the_windows_worker):
    monkeypatch.setattr(npu_worker_pairing, "_npu_worker_key", AsyncMock(return_value="y" * 64))
    worker = windows_worker(LetterManager())
    client, http = _client(worker.app)

    assert (await client.load_model(_MODEL))["success"] is False
    assert http.calls[-1] == ("POST", "/models/load", 401)


async def test_the_container_worker_hands_the_settings_to_the_code_that_loads(monkeypatch, tmp_path):
    server, _ = container_worker(monkeypatch, tmp_path)
    client, _ = _client(server.app)
    await asyncio.to_thread(add_model_file, tmp_path, "own")
    settings = {"model_path": str(tmp_path / "own.xml"), "precision": "FP16"}

    answer = await client.load_model(_MODEL, model_settings=settings)

    assert answer == {"status": "success", "model_id": _MODEL}
    assert server.model_manager.loaded_models[_MODEL]["config"] == settings


@pytest.mark.parametrize("way", ["absolute", "dots", "symlink", "model-id"])
async def test_the_container_worker_loads_a_file_from_the_model_folder_only(monkeypatch, tmp_path, way):
    folder, outside = tmp_path / "models", tmp_path / "outside.xml"
    await asyncio.to_thread(folder.mkdir)
    await asyncio.to_thread(outside.write_text, "<xml/>", encoding="utf-8")
    server, module = container_worker(monkeypatch, folder)
    monkeypatch.setattr(module, "OPENVINO_AVAILABLE", way == "model-id")  # that one is found by looking for files
    server.model_manager.core = MagicMock(available_devices=[])
    await asyncio.to_thread((folder / "link.xml").symlink_to, outside)
    path = {"absolute": outside, "dots": folder / ".." / "outside.xml", "symlink": folder / "link.xml"}.get(way)
    client, http = _client(server.app)

    model_id = "../outside" if way == "model-id" else _MODEL
    answer = await client.load_model(model_id, model_settings={"model_path": str(path)} if path else None)

    assert answer == {"success": False, "error": "A model file is loaded from the model folder only"}
    assert http.calls[-1] == ("POST", "/models/load", 400)
    assert server.model_manager.loaded_models == {}
    server.model_manager.core.compile_model.assert_not_called()


async def test_a_load_follows_no_redirect(monkeypatch):
    monkeypatch.setattr(worker_requests, "_sign", AsyncMock(return_value={}))
    health = MagicMock(status=200, json=AsyncMock(return_value={"pairing_instance": "i"}))
    moved = MagicMock(status=307, json=AsyncMock(side_effect=ValueError("no body")))
    for response in (health, moved):
        response.__aenter__.return_value = response
    http = MagicMock(get=AsyncMock(return_value=health), post=AsyncMock(return_value=moved))

    answer = await worker_requests.post_model_load(http, _URL, {"model_id": _MODEL})

    assert answer == {"success": False, "error": "The worker answered with a redirect"}
    assert http.get.await_args.kwargs["allow_redirects"] is False
    assert http.post.await_args.kwargs["allow_redirects"] is False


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
    assert (await client.check_health())["task_types"] == []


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


async def test_a_worker_the_pool_learns_takes_no_such_task_is_charged_nothing(tmp_path):
    pool = _pool(tmp_path, _SEARCHES, _WRITES)  # nothing is listed yet: the client learns it when it asks
    pool.workers[_SEARCHES].client.offload_heavy_processing.return_value = worker_requests.not_taken("text_analysis")
    excluded: set[str] = set()

    result = await pool._execute_on_worker(pool.workers[_SEARCHES], "text_analysis", {}, 0, excluded)

    assert result == worker_requests.not_taken("text_analysis") and excluded == {_SEARCHES}
    assert (pool.workers[_SEARCHES].failures, pool.workers[_SEARCHES].total_requests) == (0, 0)
    assert (await pool.execute_task("text_analysis", {}))["url"] == _WRITES


@pytest.mark.parametrize("fourth_takes", [True, False], ids=["a-fourth-takes-it", "none-takes-it"])
async def test_refusals_use_up_no_attempt_of_the_pool(tmp_path, fourth_takes):
    urls = ["http://a", "http://b", "http://c", "http://d"]  # nothing is listed yet; equal workers go by name
    pool = _pool(tmp_path, *urls)
    refusing = urls[:3] if fourth_takes else urls
    for url in refusing:
        pool.workers[url].client.offload_heavy_processing.return_value = worker_requests.not_taken("text_analysis")

    result = await pool.execute_task("text_analysis", {})

    expected = {"success": True, "url": urls[3]} if fourth_takes else worker_requests.not_taken("text_analysis")
    assert result == expected
    assert [pool.workers[url].total_requests for url in urls] == [0, 0, 0, int(fourth_takes)]


@pytest.mark.parametrize("takers", [1, 0], ids=["another-takes-it", "none-takes-it"])
async def test_the_load_balancer_goes_on_past_a_worker_that_takes_no_such_task(monkeypatch, takers):
    answers = {_SEARCHES: worker_requests.not_taken("text_analysis"), _WRITES: {"success": True}}
    if not takers:
        answers[_WRITES] = answers[_SEARCHES]
    monkeypatch.setattr(load_balancer, "publish_event", AsyncMock())
    monkeypatch.setattr(
        load_balancer,
        "NPUWorkerClient",
        lambda npu_endpoint: AsyncMock(offload_heavy_processing=AsyncMock(return_value=answers[npu_endpoint])),
    )
    balancer = load_balancer.NPULoadBalancer()
    for url in (_SEARCHES, _WRITES):
        balancer._workers[url] = load_balancer.Worker(
            worker_id=url, endpoint=url, status=WorkerStatus.ONLINE, max_concurrent_tasks=1
        )
    balancer._workers[_SEARCHES].current_load = 1  # the place it was selected into

    result = await balancer.submit_task(_SEARCHES, "text_analysis", {})

    assert result == ({"success": True} if takers else answers[_SEARCHES])
    workers = balancer._workers.values()
    assert [(w.current_load, w.total_tasks_failed) for w in workers] == [(0, 0), (0, 0)]


async def test_a_worker_that_cannot_accept_gets_its_place_back():
    balancer = load_balancer.NPULoadBalancer()
    worker = load_balancer.Worker(worker_id=_URL, endpoint=_URL, status=WorkerStatus.OFFLINE, current_load=1)
    balancer._workers[_URL] = worker

    result = await balancer.submit_task(_URL, "text_analysis", {})

    assert result["success"] is False and worker.current_load == 0


def test_what_a_worker_listed_is_not_believed_for_ever(monkeypatch):
    worker_requests.remember_task_types(_URL, {"task_types": []})
    assert worker_requests.takes_nothing(_URL) and not worker_requests.worker_takes(_URL, worker_requests.EMBED)

    monkeypatch.setattr(worker_requests, "_TASK_TYPES_TTL_S", 0.0)

    assert not worker_requests.takes_nothing(_URL) and worker_requests.worker_takes(_URL, worker_requests.EMBED)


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


async def test_the_load_balancer_tries_each_failing_worker_once(monkeypatch):
    asked: list[str] = []

    def _client(npu_endpoint):
        async def _offload(*_task):
            asked.append(npu_endpoint)
            return {"success": False, "fallback": True}

        return AsyncMock(offload_heavy_processing=_offload)

    monkeypatch.setattr(load_balancer, "publish_event", AsyncMock())
    monkeypatch.setattr(load_balancer, "NPUWorkerClient", _client)
    balancer = load_balancer.NPULoadBalancer()
    for url in (_SEARCHES, _WRITES):
        balancer._workers[url] = load_balancer.Worker(worker_id=url, endpoint=url, status=WorkerStatus.ONLINE)
    balancer._workers[_SEARCHES].current_load = 1

    result = await balancer.submit_task(_SEARCHES, "text_analysis", {}, max_retries=3)

    assert result["success"] is False and asked == [_SEARCHES, _WRITES]


async def test_the_pool_stats_do_not_count_a_worker_that_takes_nothing(tmp_path):
    _listed()
    worker_requests.remember_task_types(_WRITES, {"task_types": []})
    pool = _pool(tmp_path, _SEARCHES, _WRITES)

    stats = await pool.get_pool_stats()

    assert (stats["total_workers"], stats["healthy_workers"]) == (2, 1)
