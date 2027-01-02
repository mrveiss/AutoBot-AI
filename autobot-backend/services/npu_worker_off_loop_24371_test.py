# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Windows NPU worker does its model calls off the event loop, and lists devices once (#24371).

The worker's real model manager, routes and threads run here. Only ONNX Runtime, OpenVINO and the tokenizer are
stand-ins.
"""

import asyncio
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import numpy as np
import pytest
from fastapi import FastAPI

from autobot_shared.eventually import eventually
from testkit.npu_worker_app import WorkerApp

_WORKER = WorkerApp(
    "inference_threads",
    "model_manager",
    "onnx_device_selection",
    "worker_inference",
    "worker_metrics",
    "worker_routes",
    "worker_settings",
    "worker_state",
)
_MODEL = "nomic-embed-text"
_OPENVINO = "OpenVINOExecutionProvider"
_HELD_AT_MOST_S = 5.0
_MEETING_S = 0.5  # how long calls that must not meet are waited for
_MUST_MEET_S = 30.0  # reached only when calls that should run together do not


@pytest.fixture(autouse=True)
def _in_the_worker():
    with _WORKER.active():
        yield


class _Worker(
    _WORKER["worker_metrics"].WorkerMetricsMixin,
    _WORKER["worker_inference"].WorkerInferenceMixin,
    _WORKER["worker_routes"].WorkerRoutesMixin,
):
    def __init__(self, manager) -> None:
        self.app = FastAPI()
        self.worker_id, self.start_time = "w1", time.time()
        self.pairing_status, self.npu_optimization = {}, {}
        self.loaded_models = {_MODEL: {"real_inference": True, "device": "CPU"}}
        self._preload_failed, self._allow_mock_inference = False, False
        self._use_real_inference, self.npu_available = True, False
        self._model_manager = manager
        self.embedding_cache = _WORKER["worker_state"].LRUCache()
        self.task_stats = _WORKER["worker_state"].ThreadSafeStats()
        self._register_health_routes()
        self._register_device_routes()
        self._register_inference_routes()


def _client(worker: _Worker) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=worker.app), base_url="http://worker")


def _runtime(monkeypatch, record: list) -> list[str]:
    """Stand-ins that note the thread of each tokenizer and session call; returns the notes of device listings."""
    listings: list[str] = []

    class _Core:
        @property
        def available_devices(self):
            listings.append("listed")
            return ["CPU", "NPU"]

        def get_property(self, device, _key):
            return f"Intel {device}"

    def _tokenize(*_args, **_kwargs):
        record.append(("tokenizer", threading.current_thread()))
        return {"input_ids": np.ones((1, 2)), "attention_mask": np.ones((1, 2))}

    def _run(*_args):
        record.append(("session", threading.current_thread()))
        return [np.ones((1, 2, 2))]

    def _session(_path, sess_options, providers):
        names = [entry if isinstance(entry, str) else entry[0] for entry in providers]
        return SimpleNamespace(get_providers=lambda: names, run=_run)

    ort = SimpleNamespace(
        get_available_providers=lambda: [_OPENVINO],
        InferenceSession=_session,
        SessionOptions=SimpleNamespace,
        GraphOptimizationLevel=SimpleNamespace(ORT_ENABLE_ALL=1),
    )
    tokenizers = SimpleNamespace(AutoTokenizer=SimpleNamespace(from_pretrained=lambda *_a, **_k: _tokenize))
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    monkeypatch.setitem(sys.modules, "transformers", tokenizers)
    monkeypatch.setitem(sys.modules, "openvino", SimpleNamespace(Core=_Core))
    selection = _WORKER["onnx_device_selection"]
    parallel = {"enabled": True, "embedding_device": "NPU", "chat_device": "CPU", "fallback_device": "CPU"}
    monkeypatch.setattr(selection, "get_parallel_device_config", lambda: parallel)
    return listings


async def _loaded_manager(tmp_path):
    manager = _WORKER["model_manager"].ONNXModelManager(models_dir=tmp_path)
    manager.ensure_model_downloaded = AsyncMock(return_value=tmp_path)
    assert await manager.load_model(_MODEL)
    return manager


async def test_tokenizing_and_inference_run_off_the_event_loop(monkeypatch, tmp_path):
    calls: list = []
    _runtime(monkeypatch, calls)
    worker = _Worker(await _loaded_manager(tmp_path))

    async with _client(worker) as client:
        assert (await client.post("/embedding/generate", json=["a"])).status_code == 200

    assert [name for name, _ in calls] == ["tokenizer", "session"]
    assert threading.current_thread() not in [thread for _, thread in calls]


async def test_health_answers_while_an_inference_is_held():
    started, release = threading.Event(), threading.Event()

    def _held(_text, _model_name):
        started.set()
        if not release.wait(_HELD_AT_MOST_S):
            raise RuntimeError("nothing released the inference")
        return [1.0, 0.0]

    manager = SimpleNamespace(generate_embedding=_held, selected_device="CPU", device_of=lambda _name: "CPU")
    async with _client(_Worker(manager)) as client:
        embedding = asyncio.create_task(client.post("/embedding/generate", json=["a"]))
        await eventually(started.is_set, watch=embedding)
        health = await client.get("/health")

        assert not embedding.done()
        assert health.json()["measured"]["queue_depth"] == 1
        release.set()
        assert (await embedding).status_code == 200


async def test_no_request_lists_devices(monkeypatch, tmp_path):
    listings = _runtime(monkeypatch, [])
    manager = await _loaded_manager(tmp_path)
    listed_at_start = len(listings)

    async with _client(_Worker(manager)) as client:
        detail = (await client.get("/device-info")).json()
    assert await manager.load_model("all-MiniLM-L6-v2")  # parallel mode picks a device per load
    manager.get_device_info()  # the pairing answer

    assert listed_at_start == 1
    assert len(listings) == listed_at_start
    assert detail["model_manager"]["openvino_devices"] == ["CPU", "NPU"]


async def _met(threads, first: str, second: str, wait_s: float) -> list[bool]:
    """Whether two calls, for these two models, were ever in their threads together."""
    barrier = threading.Barrier(2)

    def _meet() -> bool:
        try:
            barrier.wait(timeout=wait_s)
        except threading.BrokenBarrierError:
            return False
        return True

    try:
        return await asyncio.gather(threads.run(first, _meet), threads.run(second, _meet))
    finally:
        await threads.close()


@pytest.mark.parametrize(
    ("limit", "second", "together"),
    [(3, "a", False), (3, "b", True), (1, "b", False)],
    ids=["one-model-one-call", "two-models-side-by-side", "the-limit-holds-over-all-models"],
)
async def test_how_many_model_calls_run_at_once(limit, second, together):
    threads = _WORKER["inference_threads"].InferenceThreads(limit)

    wait_s = _MUST_MEET_S if together else _MEETING_S

    assert await _met(threads, "a", second, wait_s) == [together, together]


async def test_a_cancelled_call_keeps_its_model_until_its_thread_ends():
    threads = _WORKER["inference_threads"].InferenceThreads(3)
    started, release = threading.Event(), threading.Event()

    def _held():
        started.set()
        release.wait(_HELD_AT_MOST_S)

    first = asyncio.create_task(threads.run("a", _held))
    await eventually(started.is_set, watch=first)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    second = asyncio.create_task(threads.run("a", lambda: "ran"))
    done, _ = await asyncio.wait({second}, timeout=_MEETING_S)

    assert not done
    release.set()
    assert await second == "ran"
    await threads.close()


async def test_a_cancelled_load_keeps_the_next_one_waiting_until_its_thread_ends(monkeypatch, tmp_path):
    _runtime(monkeypatch, [])
    manager = _WORKER["model_manager"].ONNXModelManager(models_dir=tmp_path)
    manager.ensure_model_downloaded = AsyncMock(return_value=tmp_path)
    started, release = threading.Event(), threading.Event()
    created: list[str] = []

    def _create(model_name, _path):
        created.append(model_name)
        started.set()
        release.wait(_HELD_AT_MOST_S)
        manager._sessions[model_name] = object()
        return True

    manager._create_inference_session = _create
    first = asyncio.create_task(manager.load_model(_MODEL))
    await eventually(started.is_set, watch=first)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    second = asyncio.create_task(manager.load_model(_MODEL))
    done, _ = await asyncio.wait({second}, timeout=_MEETING_S)

    assert not done
    release.set()
    assert await second is True
    assert created == [_MODEL]


@pytest.mark.parametrize("queued", [True, False], ids=["queued-at-shutdown", "asked-after-shutdown"])
async def test_a_call_the_shutdown_kept_from_running_says_so(queued):
    threads = _WORKER["inference_threads"].InferenceThreads(1)
    started, release = threading.Event(), threading.Event()

    def _held():
        started.set()
        release.wait(_HELD_AT_MOST_S)

    running = asyncio.create_task(threads.run("a", _held))
    await eventually(started.is_set, watch=running)
    waiting = asyncio.create_task(threads.run("b", lambda: "ran")) if queued else None
    await asyncio.sleep(0)  # one turn, so that the call for "b" is handed to the executor
    closing = asyncio.create_task(threads.close())
    # A queued call is dropped while the other still runs; releasing first could let it start
    await eventually(waiting.done if waiting else lambda: threads._closing)
    release.set()
    await closing

    with pytest.raises(RuntimeError, match="shutting down"):
        await (waiting or threads.run("b", lambda: "ran"))


@pytest.mark.parametrize(
    ("providers", "mem_pattern"),
    [(["DmlExecutionProvider", "CPUExecutionProvider"], False), ([_OPENVINO, "CPUExecutionProvider"], True)],
    ids=["directml", "openvino"],
)
async def test_directml_gets_a_session_without_memory_pattern(monkeypatch, tmp_path, providers, mem_pattern):
    _runtime(monkeypatch, [])
    options: list = []
    ort = sys.modules["onnxruntime"]
    monkeypatch.setattr(ort, "get_available_providers", lambda: providers)
    session = ort.InferenceSession

    def _noted(path, sess_options, providers):
        options.append(sess_options)
        return session(path, sess_options=sess_options, providers=providers)

    monkeypatch.setattr(ort, "InferenceSession", _noted)
    await _loaded_manager(tmp_path)

    assert [entry.enable_mem_pattern for entry in options] == [mem_pattern]


@pytest.mark.parametrize(("configured", "expected"), [(5, 5), (None, 3), (0, 3), (True, 3), ("many", 3)])
def test_the_limit_is_the_workers_setting(monkeypatch, configured, expected):
    settings = _WORKER["worker_settings"]
    monkeypatch.setattr(settings, "config", {"performance": {"max_concurrent_tasks": configured}})

    assert settings.get_max_concurrent_tasks() == expected


@pytest.mark.parametrize(
    ("path", "request_body"),
    [
        ("/inference", {"task_type": "embedding_generation", "model_name": _MODEL, "input_data": {"text": "a"}}),
        ("/embedding/generate", ["a"]),
        ("/search/semantic?query_text=a", {"document_embeddings": [[1.0, 1.0]], "document_metadata": [{}]}),
    ],
    ids=["inference", "embeddings", "search"],
)
async def test_a_request_during_the_shutdown_is_told_so(monkeypatch, tmp_path, path, request_body):
    _runtime(monkeypatch, [])
    worker = _Worker(await _loaded_manager(tmp_path))
    await worker.inference_threads.close()

    async with _client(worker) as client:
        answer = await client.post(path, json=request_body)

    assert (answer.status_code, answer.json()["detail"]) == (503, _WORKER["inference_threads"].STOPPING)


async def test_device_info_with_no_model_loaded_lists_off_the_loop_and_once(monkeypatch, tmp_path):
    listings = _runtime(monkeypatch, [])
    threads: list = []
    selection = _WORKER["onnx_device_selection"]
    detect = selection.OpenVINODeviceSelectionMixin._detect_openvino_devices

    def _noted(manager):
        threads.append(threading.current_thread())
        detect(manager)

    monkeypatch.setattr(selection.OpenVINODeviceSelectionMixin, "_detect_openvino_devices", _noted)
    manager = _WORKER["model_manager"].ONNXModelManager(models_dir=tmp_path)

    async with _client(_Worker(manager)) as client:
        first, second = await asyncio.gather(client.get("/device-info"), client.get("/device-info"))

    assert first.json()["model_manager"]["openvino_devices"] == second.json()["model_manager"]["openvino_devices"]
    assert len(listings) == len(threads) == 1
    assert threads[0] is not threading.current_thread()
