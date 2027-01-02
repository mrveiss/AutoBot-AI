# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend's semantic search runs on the Windows worker and ranks the documents it sends (#24342).

The backend builds its own request body; the worker's real routes and inference answer it.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import ai_hardware_accelerator
from autobot_shared import embedding_model
from services import npu_worker_manager, npu_worker_routing
from testkit.npu_worker_http import LetterManager, WorkerHttp, windows_worker, windows_worker_modules

_MODEL = "nomic-embed-text"
_DOCUMENTS = ["bbbb", "aaaa", "aabb"]


@pytest.fixture(autouse=True)
def _in_the_worker():
    with windows_worker_modules().active():
        yield


@pytest.fixture(autouse=True)
def _no_manager_in_this_process():
    """The searches below go to the one worker URL; what this process had built is put back afterwards."""
    built = npu_worker_manager.get_worker_manager.peek()
    npu_worker_manager.get_worker_manager.set_for_test(None)
    yield
    npu_worker_manager.get_worker_manager.set_for_test(built)


def _connect(monkeypatch, worker) -> WorkerHttp:
    """The backend's accelerator, sending its NPU requests into *worker*."""
    http = WorkerHttp(worker.app)
    backend = ai_hardware_accelerator.AIHardwareAccelerator.__new__(ai_hardware_accelerator.AIHardwareAccelerator)
    backend.npu_worker_url = "http://worker"

    async def _process_task(task):
        return SimpleNamespace(success=True, error=None, result=await backend._process_on_npu(task))

    accelerator = SimpleNamespace(process_task=_process_task)
    monkeypatch.setattr(ai_hardware_accelerator, "get_ai_accelerator", AsyncMock(return_value=accelerator))
    monkeypatch.setattr(npu_worker_routing, "get_http_client", lambda: http)
    monkeypatch.setattr(embedding_model, "active_npu_worker_model", lambda: _MODEL)
    return http


async def test_the_backends_search_ranks_the_documents_it_sends(monkeypatch):
    worker = windows_worker(LetterManager())
    http = _connect(monkeypatch, worker)

    found = await ai_hardware_accelerator.accelerated_semantic_search("aaa", _DOCUMENTS, top_k=2)

    assert [result["metadata"]["text"] for result in found] == ["aaaa", "aabb"]
    assert [result["index"] for result in found] == [1, 2]
    assert http.bodies[0]["model_name"] == _MODEL  # the embedding model, never the LLM
    assert http.calls == [("POST", "/inference", 200)]
    assert list(worker.loaded_models) == [_MODEL]


async def test_a_simulating_worker_marks_its_ranking_and_the_backend_refuses_it(monkeypatch):
    http = _connect(monkeypatch, windows_worker())

    with pytest.raises(RuntimeError, match="made-up"):
        await ai_hardware_accelerator.accelerated_semantic_search("aaa", _DOCUMENTS)

    answer = await http.post("http://worker/inference", json=http.bodies[0])
    assert (await answer.json())["result"]["mock"] is True


def _search(documents, task_type: str = "semantic_search") -> dict:
    return {"task_type": task_type, "model_name": _MODEL, "input_data": {"query": "a", "documents": documents}}


@pytest.mark.parametrize(
    ("documents", "status"),
    [(["a", "b"], 200), ([], 200), (["a", "b", "ab"], 500), (["a", 1], 500), ("a", 500)],
    ids=["at-the-limit", "none", "over-the-limit", "no-text", "no-list"],
)
async def test_the_worker_bounds_the_documents_by_its_cache_size(documents, status):
    worker = windows_worker(LetterManager())
    worker.embedding_cache = windows_worker_modules()["worker_state"].LRUCache(max_size=2)

    answer = await WorkerHttp(worker.app).post("http://worker/inference", json=_search(documents))

    assert answer.status == status


async def test_a_task_type_the_worker_does_not_know_loads_no_model():
    worker = windows_worker(LetterManager())

    answer = await WorkerHttp(worker.app).post("http://worker/inference", json=_search(["a"], "chat_inference"))

    assert (answer.status, worker.loaded_models) == (500, {})
