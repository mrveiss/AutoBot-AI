# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An NPU worker app behind the HTTP client the product code uses, and the Windows worker to put there (#24342).

No socket is opened: requests go into the app in this process.
"""

import asyncio
import importlib.util
import json as jsonlib
import sys
import time
from functools import cache
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI

from autobot_shared.fastapi_validation_handlers import register_validation_error_handlers
from autobot_shared.paths import project_root
from testkit.npu_worker_app import WorkerApp

_CONTAINER = project_root() / "autobot-infrastructure" / "autobot-npu-worker" / "docker"


class _Answer:
    """A response as the product code reads it: ``status``, ``await json()``, ``async with``."""

    def __init__(self, response: httpx.Response) -> None:
        self.status, self._response = response.status_code, response

    async def json(self):
        return self._response.json()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


class WorkerHttp:
    """``get`` and ``post`` of the shared HTTP client, answered by *app*; ``calls`` keeps what was asked."""

    def __init__(self, app) -> None:
        self.app = app
        self.calls: list[tuple[str, str, int]] = []
        self.bodies: list[dict] = []

    async def get(self, url: str, **_options) -> _Answer:
        return await self._send("GET", url, None)

    async def post(self, url: str, json=None, data: bytes | None = None, headers=None, **_options) -> _Answer:
        self.bodies.append(json if data is None else jsonlib.loads(data))
        return await self._send("POST", url, json, data, headers)

    async def _send(self, method: str, url: str, body, data: bytes | None = None, headers=None) -> _Answer:
        # inline, so that the egress sweep sees a client that opens no socket (#18765)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False)) as client:
            response = await client.request(method, url, json=body, content=data, headers=headers)
        self.calls.append((method, urlsplit(url).path, response.status_code))
        return _Answer(response)


@cache
def windows_worker_modules() -> WorkerApp:
    """The Windows worker's modules a worker is put together from."""
    return WorkerApp(
        "worker_caller_auth", "worker_inference", "worker_metrics", "worker_routes", "worker_startup", "worker_state"
    )


def windows_worker(manager=None):
    """The Windows worker's real startup, inference and routes: over *manager*, or simulating without one."""
    modules = windows_worker_modules()
    bases = tuple(
        getattr(modules[module], mixin)
        for module, mixin in (
            ("worker_metrics", "WorkerMetricsMixin"),
            ("worker_inference", "WorkerInferenceMixin"),
            ("worker_startup", "WorkerStartupMixin"),
            ("worker_routes", "WorkerRoutesMixin"),
        )
    )
    worker = type("_Worker", bases, {})()
    worker.app = FastAPI()
    register_validation_error_handlers(worker.app)
    worker.worker_id, worker.start_time = "w1", time.time()
    worker.pairing_status, worker.npu_optimization, worker.loaded_models = {}, {}, {}
    worker._preload_failed, worker.npu_available = False, False
    worker._use_real_inference, worker._allow_mock_inference = manager is not None, manager is None
    worker._model_manager, worker._models_lock = manager, asyncio.Lock()
    worker.embedding_cache = modules["worker_state"].LRUCache()
    worker.task_stats = modules["worker_state"].ThreadSafeStats()
    worker._register_health_routes()
    worker._register_inference_routes()
    worker._register_model_routes()
    worker._register_log_level_routes()
    return worker


class LetterManager:
    """A model manager whose vector counts the letters ``a`` and ``b``, so a ranking can be told."""

    selected_device = "CPU"

    async def load_model(self, _model_name: str) -> bool:
        return True

    def device_of(self, _model_name: str) -> str:
        return self.selected_device

    def get_device_info(self) -> dict:
        return {}

    def generate_embedding(self, text: str, _model_name: str) -> list[float]:
        return [float(text.count("a")), float(text.count("b")), 0.1]


def _load_from_container(monkeypatch, name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _CONTAINER / filename)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


class _Core:
    """OpenVINO's runtime on a machine without a device; it "compiles" any model file that is there."""

    available_devices: list[str] = []

    def compile_model(self, _path: str, _device: str) -> object:
        return object()


def add_model_file(cache_dir, model_id: str) -> None:
    """The file the container worker looks for before it loads *model_id*."""
    (cache_dir / f"{model_id}.xml").write_text("<xml/>", encoding="utf-8")


def container_worker(monkeypatch, cache_dir):
    """The container worker's server with its model manager, without a device: ``(server, manager module)``."""
    monkeypatch.setitem(sys.modules, "structlog", MagicMock())  # the image's logger; the server configures it
    manager = _load_from_container(monkeypatch, "npu_model_manager", "npu_model_manager.py")
    monkeypatch.setattr(manager, "OPENVINO_AVAILABLE", True)
    monkeypatch.setattr(manager, "Core", _Core, raising=False)
    server = _load_from_container(monkeypatch, "npu_inference_server_24342", "npu_inference_server.py")
    monkeypatch.setattr(server, "model_manager", manager.NPUModelManager(model_cache_dir=str(cache_dir)))
    return server, manager
