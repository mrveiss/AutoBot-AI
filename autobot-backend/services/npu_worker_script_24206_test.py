# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The older NPU worker script reports no made-up figure, and marks its simulated answers (#24206)."""

import importlib.util
import platform
import re
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from autobot_shared.npu_worker_report import FIGURES, device, has_npu, measured_figures, reported_loaded_models
from autobot_shared.paths import project_root

_SCRIPT = project_root() / "autobot-infrastructure" / "shared" / "scripts" / "utilities" / "npu_worker.py"
#: Figures the script made up or never updated.
_GONE = ("npu_status", "stats", "task_stats", "npu_utilization_percent", "average_response_time_ms")
_TASKS = ("chat_inference", "embedding_generation", "text_classification")


def _worker():
    spec = importlib.util.spec_from_file_location("npu_worker_script_24206", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    worker = module.NPUWorker()
    worker.start_time = time.time()
    worker.npu_available, worker.npu_present = True, True
    worker.loaded_models = {"m": {"device": "NPU", "size_mb": 800, "load_time": 1.0}}
    return worker


def _ask(client: TestClient, task_type: str) -> dict:
    request = {"task_type": task_type, "model_name": "m", "input_data": {"text": "a", "message": "a"}}
    return client.post("/inference", json=request).json()


@pytest.mark.parametrize("path", ["/health", "/stats"])
def test_health_and_stats_hold_only_what_was_counted(path):
    client = TestClient(_worker().app)
    assert [_ask(client, task)["status"] for task in (*_TASKS, "unknown")] == ["completed"] * 3 + ["failed"]

    answer = client.get(path).json()

    assert not set(_GONE) & set(answer)
    assert set(answer["measured"]) == {"failed_count", "uptime_seconds"} <= set(FIGURES)
    assert measured_figures(answer)["failed_count"] == 1
    assert measured_figures(answer)["inference_count"] is None  # every completed answer was simulated
    assert (has_npu(answer), device(answer)) == (True, None)


def test_the_loaded_models_keep_their_shared_name_and_no_sleep_is_a_load_time():
    client = TestClient(_worker().app)
    client.post("/model/load", params={"model_name": "other-3b"})  # the script's own load, and its own estimate

    assert reported_loaded_models(client.get("/health").json()) == ["m", "other-3b"]
    loaded = client.get("/stats").json()["loaded_models"]
    assert loaded["other-3b"] == {"estimated_size_mb": 2000, "last_used": "never"}


@pytest.mark.parametrize("task_type", _TASKS)
def test_a_simulated_answer_says_so_and_names_no_device_or_confidence(task_type):
    answer = _ask(TestClient(_worker().app), task_type)

    assert answer["result"]["mock"] is True
    assert not {"device", "confidence"} & set(answer["result"])
    assert "npu_utilization_percent" not in answer


def test_no_answer_text_names_a_device():
    client = TestClient(_worker().app)

    loaded = client.post("/model/load", params={"model_name": "other"}).json()
    texts = [str(_ask(client, task)["result"]) for task in _TASKS]

    assert loaded["mock"] is True
    assert not [text for text in (*texts, str(loaded)) if re.search("NPU|GPU|CPU", text)]


@pytest.mark.parametrize(("devices", "expected"), [(["CPU", "NPU"], True), (["CPU", "GPU"], False), ([], None)])
async def test_npu_present_is_what_openvino_listed(monkeypatch, devices, expected):
    worker = _worker()
    worker.npu_present, worker.load_default_models = None, AsyncMock()
    runtime = SimpleNamespace(Core=lambda: SimpleNamespace(available_devices=devices))
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setitem(sys.modules, "openvino", SimpleNamespace(runtime=runtime))
    monkeypatch.setitem(sys.modules, "openvino.runtime", runtime)

    await worker.initialize_npu()

    assert worker.npu_present is expected


async def test_npu_present_is_unknown_where_nobody_looked(monkeypatch):
    worker = _worker()
    worker.npu_present = None
    monkeypatch.setattr(platform, "system", lambda: "Linux")

    await worker.initialize_npu()

    answer = TestClient(worker.app).get("/health").json()
    assert answer["npu_present"] is None  # sent as null, not left out and not false
