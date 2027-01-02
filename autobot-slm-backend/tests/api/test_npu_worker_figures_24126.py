# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's NPU routes: asked on the worker's port, and null for what a worker did not report (#24126)."""

import json
from types import SimpleNamespace

import pytest

from testkit.fake_async_session import FakeAsyncSession

pytest.importorskip("fastapi")

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import npu as npu_api  # noqa: E402

_REAL_CLIENT = httpx.AsyncClient
_FULL = {
    "status": "healthy",
    "device": "NPU",
    "npu_present": True,
    "loaded_models": ["nomic-embed-text"],
    "measured": {
        "inference_count": 10,
        "failed_count": 1,
        "queue_depth": 2,
        "average_inference_time_ms": 20.0,
        "utilization_percent": 50.0,
        "memory_total_mb": 2048,
        "uptime_seconds": 90.4,
    },
}
#: A worker that measured only its requests; it gives no time, because it answered none.
_SPARSE = {"status": "healthy", "device": "CPU", "loaded_models": [], "measured": {"inference_count": 0}}


def _node(name: str, **npu) -> SimpleNamespace:
    # ssh_port has the default of every node: no route may ask the worker there.
    return SimpleNamespace(
        node_id=name, ip_address=name, ssh_port=22, roles=["npu-worker"], extra_data={"gpu": [], "npu": npu}
    )


@pytest.fixture
def fleet(monkeypatch):
    """Serve the NPU routes over the given nodes; a node without an answer refuses the connection."""
    asked: list[httpx.URL] = []

    def _start(nodes: list[SimpleNamespace], answers: dict) -> TestClient:
        def _worker(request: httpx.Request) -> httpx.Response:
            asked.append(request.url)
            if request.url.host not in answers:
                raise httpx.ConnectError("refused", request=request)
            answer = answers[request.url.host]
            code, body = answer if isinstance(answer, tuple) else (200, json.dumps(answer))
            return httpx.Response(code, text=body)

        monkeypatch.setattr(
            npu_api.httpx, "AsyncClient", lambda **_kw: _REAL_CLIENT(transport=httpx.MockTransport(_worker))
        )
        app = FastAPI()
        app.include_router(npu_api.router)

        async def _db():
            yield FakeAsyncSession(default_result=list(nodes))

        app.dependency_overrides[npu_api.get_db] = _db
        app.dependency_overrides[npu_api.get_current_user] = lambda: {"sub": "tester"}
        return TestClient(app)

    _start.asked = asked
    return _start


def test_a_worker_is_asked_on_its_own_port_by_every_route(fleet):
    client = fleet([_node("full")], {"full": _FULL})

    client.post("/npu/nodes/full/detect")
    client.get("/npu/metrics")
    client.get("/npu/nodes/full/metrics")

    assert [(url.port, url.path) for url in fleet.asked] == [(npu_api._ssot_config.port.npu, "/health")] * 3


def test_a_detected_worker_is_stored_as_detected_with_what_it_said(fleet):
    node = _node("full")
    client = fleet([node], {"full": _FULL})
    before = node.extra_data

    assert client.post("/npu/nodes/full/detect").json()["success"] is True

    # A new dict: the database column does not notice a change inside the one it loaded.
    assert node.extra_data is not before and before["npu"] == {}
    assert node.extra_data["gpu"] == []
    shown = client.get("/npu/nodes/full/status").json()
    assert (shown["detectionStatus"], shown["loadedModels"], shown["queueDepth"]) == (
        "detected",
        ["nomic-embed-text"],
        2,
    )
    assert shown["capabilities"] == {
        "models": ["nomic-embed-text"],
        "maxConcurrent": None,
        "memoryGB": 2.0,
        "deviceType": "intel-npu",
        "npuAvailable": True,
        "utilization": 50.0,
        "taskTypes": None,
    }


@pytest.mark.parametrize(
    ("sent", "shown"),
    [
        ({"task_types": ["embedding_generation"]}, ["embedding_generation"]),
        ({"task_types": []}, []),
        ({}, None),
    ],
    ids=["takes tasks", "takes none", "sends no list"],
)
def test_the_kinds_of_task_a_worker_lists_are_kept_and_no_list_stays_unknown(fleet, sent, shown):
    client = fleet([_node("sparse")], {"sparse": {**_SPARSE, "npu_present": True, **sent}})

    client.post("/npu/nodes/sparse/detect")

    capabilities = client.get("/npu/nodes/sparse/status").json()["capabilities"]
    assert (capabilities["taskTypes"], capabilities["npuAvailable"]) == (shown, True)


@pytest.mark.parametrize("found", [True, False, None])
def test_whether_a_worker_found_an_npu_is_kept_as_it_said(fleet, found):
    client = fleet([_node("sparse")], {"sparse": {**_SPARSE, "npu_present": found}})

    client.post("/npu/nodes/sparse/detect")

    assert client.get("/npu/nodes/sparse/status").json()["capabilities"]["npuAvailable"] is found


@pytest.mark.parametrize(
    "answers",
    [{}, {"gone": (503, json.dumps(_FULL))}, {"gone": (200, "<html>")}, {"gone": (200, "[]")}],
    ids=["no answer", "not ready", "no json", "no object"],
)
def test_a_worker_that_gives_no_answer_is_not_detected_and_has_no_figure(fleet, answers):
    node = _node("gone", detection_status="detected", capabilities={"utilization": 50.0}, queue_depth=4)
    client = fleet([node], answers)

    detection = client.post("/npu/nodes/gone/detect").json()
    metrics = client.get("/npu/nodes/gone/metrics").json()

    assert detection["success"] is False and detection["message"]
    stored = node.extra_data["npu"]
    assert (stored["detection_status"], stored["capabilities"], stored["queue_depth"]) == ("failed", None, None)
    assert stored["detection_error"] == detection["message"]
    assert (metrics.pop("node_id"), metrics.pop("online")) == ("gone", False)
    assert set(metrics.values()) == {None}


def test_a_figure_that_was_left_out_is_null_and_a_measured_zero_is_not(fleet):
    metrics = fleet([_node("sparse")], {"sparse": _SPARSE}).get("/npu/nodes/sparse/metrics").json()

    assert (metrics["online"], metrics["inference_count"]) == (True, 0)
    for name in ("utilization", "avg_latency_ms", "queue_depth", "memory_total_gb", "uptime_seconds", "error_count"):
        assert metrics[name] is None


def test_the_fleet_counts_only_the_workers_that_reported_the_figure(fleet):
    nodes = [_node("full"), _node("sparse"), _node("gone")]

    metrics = fleet(nodes, {"full": _FULL, "sparse": _SPARSE}).get("/npu/metrics").json()

    assert (metrics["total_nodes"], metrics["online_nodes"]) == (3, 2)
    assert (metrics["avg_utilization"], metrics["avg_latency_ms"]) == (50.0, 20.0)
    assert (metrics["total_inference_count"], metrics["total_queue_depth"]) == (10, 2)
    assert metrics["total_throughput_rps"] is None


@pytest.mark.parametrize(
    ("stored", "status"), [("completed", "detected"), ("failed", "failed"), ("pending", "pending")]
)
def test_a_record_from_before_the_measured_figures_shows_the_worker_without_them(fleet, stored, status):
    older = _node(
        "older",
        detection_status=stored,
        capabilities={"utilization": 0.0, "memory_gb": 0.0},
        loaded_models=["old"],
        queue_depth=0,
    )

    shown = fleet([older], {}).get("/npu/nodes/older/status").json()

    assert (shown["detectionStatus"], shown["capabilities"]) == (status, None)
    assert (shown["loadedModels"], shown["queueDepth"]) == ([], None)


def test_a_new_role_asks_the_worker_and_says_when_it_does_not_answer(fleet):
    node = _node("new")
    node.roles = []

    assigned = fleet([node], {}).post("/npu/nodes/new/assign-role").json()

    assert assigned["success"] is True and "does not answer" in assigned["message"]
    assert node.roles == ["npu-worker"]
    assert node.extra_data["npu"]["detection_status"] == "failed"
    assert node.extra_data["gpu"] == []


def test_a_saved_configuration_reaches_the_node_and_keeps_the_rest(fleet):
    node = _node("full", detection_status="detected")
    before = node.extra_data

    fleet([node], {}).put("/npu/nodes/full/config", json={"priority": 3})

    assert node.extra_data is not before
    assert node.extra_data["npu"]["config"]["priority"] == 3
    assert node.extra_data["npu"]["detection_status"] == "detected"
