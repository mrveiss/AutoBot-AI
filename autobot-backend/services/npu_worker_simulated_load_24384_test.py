# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A model whose real load failed answers as the simulated model it is listed as, or is not listed (#24384).

The Windows worker's real startup, inference, routes and counters run here, over a model manager that loads nothing.
"""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from testkit.npu_worker_app import WorkerApp

_WORKER = WorkerApp(
    "worker_caller_auth", "worker_inference", "worker_metrics", "worker_routes", "worker_startup", "worker_state"
)
_MODEL = "nomic-embed-text"
_OTHER = "all-MiniLM-L6-v2"


class _Manager:
    """``nomic-embed-text`` fails to load; any other model loads and answers."""

    selected_device = "CPU"

    async def load_model(self, model_name: str) -> bool:
        return model_name != _MODEL

    def device_of(self, _model_name: str) -> str:
        return self.selected_device

    def get_device_info(self) -> dict:
        return {}

    def generate_embedding(self, _text: str, model_name: str) -> list[float]:
        if model_name == _MODEL:
            raise RuntimeError(f"Model {model_name} not loaded")
        return [1.0, 0.0]


class _Worker(
    _WORKER["worker_metrics"].WorkerMetricsMixin,
    _WORKER["worker_inference"].WorkerInferenceMixin,
    _WORKER["worker_startup"].WorkerStartupMixin,
    _WORKER["worker_routes"].WorkerRoutesMixin,
):
    def __init__(self, allow_simulated: bool) -> None:
        self.app = FastAPI()
        self.worker_id, self.start_time = "w1", time.time()
        self.pairing_status, self.npu_optimization, self.loaded_models = {}, {}, {}
        self._preload_failed, self._allow_mock_inference = False, allow_simulated
        self._use_real_inference, self.npu_available = True, False
        self._model_manager, self._models_lock = _Manager(), asyncio.Lock()
        self.embedding_cache = _WORKER["worker_state"].LRUCache()
        self.task_stats = _WORKER["worker_state"].ThreadSafeStats()
        self._register_health_routes()
        self._register_inference_routes()
        self._register_model_routes()


@pytest.fixture(autouse=True)
def _in_the_worker(monkeypatch):
    startup = _WORKER["worker_startup"]
    monkeypatch.setattr(startup, "asyncio", SimpleNamespace(sleep=AsyncMock()))  # the pretended loading time
    with _WORKER.active():
        yield


def _embed(client: TestClient, model_name: str, text: str = "a"):
    task = {"task_type": "embedding_generation", "model_name": model_name, "input_data": {"text": text}}
    return client.post("/inference", json=task)


def test_a_failed_real_load_answers_with_the_stand_in_and_says_so_everywhere():
    worker = _Worker(allow_simulated=True)
    client = TestClient(worker.app)

    first = _embed(client, _MODEL)

    assert first.status_code == 200
    assert (first.json()["result"]["mock"], first.json()["result"]["device"]) == (True, None)
    listed = client.post("/embedding/generate", json=["b"]).json()
    assert (listed["mock"], listed["real_inference"]) == (True, False)
    assert _MODEL in client.get("/health").json()["loaded_models"]
    assert client.get("/stats").json()["loaded_models"][_MODEL]["real_inference"] is False
    benchmarks = client.get("/performance/benchmark").json()["benchmark_results"]["benchmarks"]
    assert [benchmark["mock"] for benchmark in benchmarks.values()] == [True, True]


@pytest.mark.parametrize(("model_name", "simulated"), [(_MODEL, True), (_OTHER, False)])
def test_optimize_says_whether_the_model_is_simulated(model_name, simulated):
    worker = _Worker(allow_simulated=True)
    for guard in _WORKER["worker_caller_auth"].MAIN_HOST_ONLY:
        worker.app.dependency_overrides[guard.dependency] = lambda: None

    answer = TestClient(worker.app).post("/model/optimize", params={"model_name": model_name})

    assert answer.json()["mock"] is simulated


def test_a_real_model_without_a_load_record_is_not_called_simulated():
    client = TestClient(_Worker(allow_simulated=True).app)

    answer = client.post("/embedding/generate", json=["a"], params={"model_name": _OTHER}).json()

    assert (answer["mock"], answer["real_inference"]) == (False, True)


def test_answers_of_a_simulated_model_are_not_counted_as_inferences():
    client = TestClient(_Worker(allow_simulated=True).app)
    documents = {"document_embeddings": [[1.0] * 768], "document_metadata": [{}]}

    _embed(client, _MODEL)
    client.post("/embedding/generate", json=["b"])
    client.post("/search/semantic", params={"query_text": "q"}, json=documents)

    stats = client.get("/stats").json()["task_stats"]
    counted = ("tasks_completed", "embedding_generations", "semantic_searches")
    assert [stats[name] for name in counted] == [0, 0, 0]
    assert stats["average_response_time_ms"] is None
    assert client.get("/health").json()["measured"]["inference_count"] == 0

    assert _embed(client, _OTHER).json()["result"]["mock"] is False  # the contrast: a model that did load
    stats = client.get("/stats").json()["task_stats"]
    assert (stats["tasks_completed"], stats["embedding_generations"]) == (1, 1)


def test_a_failed_real_load_still_fails_where_simulated_loads_are_not_allowed():
    worker = _Worker(allow_simulated=False)
    client = TestClient(worker.app)

    assert _embed(client, _MODEL).status_code == 500
    assert worker.loaded_models == {}
    assert client.get("/health").json()["loaded_models"] == []
