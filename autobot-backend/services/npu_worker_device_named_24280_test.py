# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Windows NPU worker names the device the model manager selected, and none it only assumed (#24280).

The worker's real model manager, startup and routes run here. Only ONNX Runtime, OpenVINO and the tokenizer are
stand-ins, and the embedding call itself.
"""

import asyncio
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from testkit.npu_worker_app import WorkerApp

_WORKER = WorkerApp(
    "model_manager",
    "onnx_device_selection",
    "worker_caller_auth",
    "worker_inference",
    "worker_metrics",
    "worker_routes",
    "worker_startup",
    "worker_state",
)
_MODEL = "nomic-embed-text"
_OPENVINO = "OpenVINOExecutionProvider"


class _Worker(
    _WORKER["worker_metrics"].WorkerMetricsMixin,
    _WORKER["worker_inference"].WorkerInferenceMixin,
    _WORKER["worker_startup"].WorkerStartupMixin,
    _WORKER["worker_routes"].WorkerRoutesMixin,
):
    def __init__(self, manager) -> None:
        self.app = FastAPI()
        self.worker_id, self.start_time = "w1", time.time()
        self.pairing_status, self.npu_optimization, self.loaded_models = {}, {}, {}
        self._preload_failed, self._allow_mock_inference = False, False
        self._use_real_inference, self.npu_available = True, False
        self._model_manager, self._models_lock = manager, asyncio.Lock()
        self.embedding_cache = _WORKER["worker_state"].LRUCache()
        self.task_stats = _WORKER["worker_state"].ThreadSafeStats()
        self._register_health_routes()
        self._register_device_routes()
        self._register_inference_routes()
        self._register_model_routes()


def _runtime(
    monkeypatch,
    providers: list[str],
    devices: list[str] | None,
    parallel: dict | None = None,
    fallback: list[str] | None = None,
) -> None:
    """A machine with these ONNX Runtime providers; ``devices`` None is one without the ``openvino`` package.

    A session uses every provider it asked for, unless ``fallback`` names the ones it ended up with.
    """

    def _session(_path, sess_options, providers):
        names = [entry if isinstance(entry, str) else entry[0] for entry in providers]
        return SimpleNamespace(get_providers=lambda: fallback or names)

    ort = SimpleNamespace(
        get_available_providers=lambda: providers,
        InferenceSession=_session,
        SessionOptions=SimpleNamespace,
        GraphOptimizationLevel=SimpleNamespace(ORT_ENABLE_ALL=1),
    )
    core = SimpleNamespace(available_devices=devices, get_property=lambda device, _key: f"Intel {device}")
    tokenizers = SimpleNamespace(AutoTokenizer=SimpleNamespace(from_pretrained=lambda *_a, **_k: None))
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    monkeypatch.setitem(sys.modules, "transformers", tokenizers)
    monkeypatch.setitem(sys.modules, "openvino", None if devices is None else SimpleNamespace(Core=lambda: core))
    selection = _WORKER["onnx_device_selection"]
    monkeypatch.setattr(selection, "get_device_priority", lambda: ["NPU", "GPU", "CPU"])
    monkeypatch.setattr(selection, "get_parallel_device_config", lambda: parallel or {"enabled": False})


async def _loaded_worker(tmp_path, providers: list[str]) -> _Worker:
    """A worker that has detected the machine and loaded the embedding model."""
    manager = _WORKER["model_manager"].ONNXModelManager(models_dir=tmp_path)
    manager.ensure_model_downloaded = AsyncMock(return_value=tmp_path)
    manager.generate_embedding = lambda _text, _model_name: [1.0, 0.0]
    worker = _Worker(manager)
    worker._detect_npu_provider(providers)
    await worker.load_and_optimize_model(_MODEL)
    return worker


def _optimized(worker: _Worker) -> bool:
    """What ``POST /model/optimize`` answers, with the main host's signature taken as given."""
    for guard in _WORKER["worker_caller_auth"].MAIN_HOST_ONLY:
        worker.app.dependency_overrides[guard.dependency] = lambda: None
    return TestClient(worker.app).post("/model/optimize", params={"model_name": _MODEL}).json()["optimized_for_npu"]


def _named_devices(client: TestClient) -> dict[str, str | None]:
    """The device as each answer of the worker names it."""
    task = {"task_type": "embedding_generation", "model_name": _MODEL, "input_data": {"text": "a"}}
    documents = {"document_embeddings": [[1.0, 0.0]], "document_metadata": [{}]}
    first = client.post("/inference", json=task).json()["result"]
    cached = client.post("/inference", json=task).json()["result"]
    assert cached["cache_hit"] is True
    benchmarks = client.get("/performance/benchmark").json()["benchmark_results"]["benchmarks"]
    detail = client.get("/device-info").json()
    return {
        "health": client.get("/health").json()["device"],
        "inference": first["device"],
        "cached inference": cached["device"],
        "embedding": client.post("/embedding/generate", json=["b"]).json()["device"],
        "search": client.post("/search/semantic", params={"query_text": "q"}, json=documents).json()["device"],
        "benchmark embedding": benchmarks["embedding_generation"]["device_used"],
        "benchmark search": benchmarks["semantic_search"]["device_used"],
        "device-info": detail["selected_device"],
        "device-info manager": detail["model_manager"]["selected_device"],
        "device-info model": detail["loaded_models"][_MODEL]["device"],
        "stats model": client.get("/stats").json()["loaded_models"][_MODEL]["device"],
    }


async def _answers(monkeypatch, tmp_path, providers, devices, parallel=None) -> tuple[_Worker, dict]:
    with _WORKER.active():
        _runtime(monkeypatch, providers, devices, parallel)
        worker = await _loaded_worker(tmp_path, providers)
        return worker, _named_devices(TestClient(worker.app))


async def test_a_worker_on_a_gpu_never_says_npu(monkeypatch, tmp_path):
    worker, named = await _answers(monkeypatch, tmp_path, [_OPENVINO], ["CPU", "GPU"])

    assert worker.npu_available is True  # it counts a GPU, which is why the answers said "NPU"
    assert named == dict.fromkeys(named, "GPU")
    assert _optimized(worker) is False  # optimized for a GPU is not optimized for an NPU


async def test_a_directml_worker_names_directml_and_no_npu(monkeypatch, tmp_path):
    _, named = await _answers(monkeypatch, tmp_path, ["DmlExecutionProvider"], None)

    assert named == dict.fromkeys(named, "DirectML")


async def test_a_worker_on_an_npu_says_npu(monkeypatch, tmp_path):
    worker, named = await _answers(monkeypatch, tmp_path, [_OPENVINO], ["CPU", "NPU"])

    assert named == dict.fromkeys(named, "NPU")
    assert _optimized(worker) is True


async def test_a_worker_on_the_processor_says_cpu(monkeypatch, tmp_path):
    _, named = await _answers(monkeypatch, tmp_path, ["CPUExecutionProvider"], None)

    assert named == dict.fromkeys(named, "CPU")


async def test_an_assumed_device_is_named_nowhere(monkeypatch, tmp_path):
    worker, named = await _answers(monkeypatch, tmp_path, [_OPENVINO], None)

    assert worker.npu_available is True
    assert named == dict.fromkeys(named, None)
    with _WORKER.active():
        _runtime(monkeypatch, [_OPENVINO], None)
        info = worker._model_manager.get_device_info()
    assert (info["is_npu"], info["default_openvino_device"], info["device_name"]) == (False, None, None)


async def test_an_empty_device_list_is_not_a_finding(monkeypatch, tmp_path):
    worker, named = await _answers(monkeypatch, tmp_path, [_OPENVINO], [])

    assert named == dict.fromkeys(named, None)
    assert worker.npu_present is None  # nothing was listed, so "no NPU" was not found out


async def test_parallel_mode_names_the_device_of_the_workload(monkeypatch, tmp_path):
    parallel = {"enabled": True, "embedding_device": "GPU.1", "fallback_device": "CPU"}

    worker, named = await _answers(monkeypatch, tmp_path, [_OPENVINO], ["CPU", "GPU.1", "NPU"], parallel)

    assert named == dict.fromkeys(named, "GPU.1")
    with _WORKER.active():
        _runtime(monkeypatch, [_OPENVINO], ["CPU", "GPU.1", "NPU"], parallel)
        info = worker._model_manager.get_device_info()
        assert (info["selected_device"], info["is_npu"]) == ("GPU.1", False)
        # The default device is the NPU, and is named as the default
        assert info["default_openvino_device"] == "NPU" and "openvino_device" not in info
        assert _optimized(worker) is False


async def test_a_model_loaded_again_keeps_the_device_of_its_session(monkeypatch, tmp_path):
    parallel = {"enabled": True, "embedding_device": "GPU.1", "chat_device": "NPU", "fallback_device": "CPU"}
    with _WORKER.active():
        _runtime(monkeypatch, [_OPENVINO], ["CPU", "GPU.1", "NPU"], parallel)
        first = await _loaded_worker(tmp_path, [_OPENVINO])
        await first.load_and_optimize_model("llama-chat")
        second = _Worker(first._model_manager)  # has no record yet; the manager already has the session
        await second.load_and_optimize_model(_MODEL)

    assert first.loaded_models["llama-chat"]["device"] == "NPU"
    assert second.loaded_models[_MODEL]["device"] == "GPU.1"
    assert second.loaded_models[_MODEL]["optimized_for_npu"] is False
    # Whatever else the record holds does not name the other model's device
    assert second.loaded_models[_MODEL].get("device_info", {}).get("selected_device") in (None, "GPU.1")


async def test_a_load_during_device_info_does_not_split_the_answer(monkeypatch, tmp_path):
    with _WORKER.active():
        _runtime(monkeypatch, [_OPENVINO], ["CPU", "NPU"])
        worker = await _loaded_worker(tmp_path, [_OPENVINO])
        manager = worker._model_manager
        snapshot = manager.get_device_info

        def _then_another_load():
            info = snapshot()
            manager._selected_device = "GPU"  # what the loading thread writes
            return info

        manager.get_device_info = _then_another_load
        detail = TestClient(worker.app).get("/device-info").json()

    assert (detail["selected_device"], detail["model_manager"]["selected_device"]) == ("NPU", "NPU")


async def test_a_session_that_fell_back_does_not_bring_the_assumed_device_back(monkeypatch, tmp_path):
    with _WORKER.active():
        _runtime(monkeypatch, [_OPENVINO], None, fallback=["CPUExecutionProvider"])
        worker = await _loaded_worker(tmp_path, [_OPENVINO])
        info = worker._model_manager.get_device_info()

    assert (worker.device_in_use(_MODEL), info["selected_device"]) == ("CPU", "CPU")
    assert (info["is_npu"], info["default_openvino_device"], info["device_name"]) == (False, None, "CPU")


async def test_a_mock_model_runs_on_no_device(monkeypatch):
    startup = _WORKER["worker_startup"]
    monkeypatch.setattr(startup, "asyncio", SimpleNamespace(sleep=AsyncMock()))
    with _WORKER.active():
        worker = _Worker(SimpleNamespace(load_model=AsyncMock(return_value=False), selected_device="NPU"))
        worker._allow_mock_inference, worker.npu_available = True, True
        await worker.load_and_optimize_model(_MODEL)

    assert worker.loaded_models[_MODEL]["device"] is None
    assert worker.loaded_models[_MODEL]["optimized_for_npu"] is False
    assert worker.device_in_use(_MODEL) is None


def test_a_worker_without_a_model_manager_names_no_device():
    with _WORKER.active():
        worker = _Worker(None)
        worker.npu_available = True
        client = TestClient(worker.app)

        assert client.get("/health").json()["device"] is None
        assert client.get("/device-info").json()["selected_device"] is None
