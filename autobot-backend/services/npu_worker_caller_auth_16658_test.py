# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#16658: the Windows NPU worker changes its pairing only for the main host that signs the request.

Both sides are the real code: the backend's :mod:`services.npu_worker_pairing` signs, the
worker's own routes and ``worker_caller_auth`` check. Only the key lookups are replaced.
"""

import asyncio
import importlib
import json
import time
from typing import Iterator
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from autobot_shared import service_signing
from autobot_shared.ssot_role_mirrors import SERVICE_AUTH_TIMESTAMP_WINDOW_DEFAULT
from services import npu_worker_pairing as pairing
from testkit.npu_worker_app import APP_DIR, WorkerApp

_WORKER = WorkerApp("worker_caller_auth", "worker_pairing", "worker_routes", "worker_state")
_caller_auth = _WORKER["worker_caller_auth"]
_pairing = _WORKER["worker_pairing"]
_KEY = "ab" * 32
_PAIR_BODY = json.dumps({"worker_id": "w1", "main_host": "main:1", "config": None}).encode("utf-8")


class _Worker(_pairing.WorkerPairingMixin, _WORKER["worker_routes"].WorkerRoutesMixin):
    """The worker's real pairing and model routes, without a model behind them."""

    def __init__(self) -> None:
        self.app = FastAPI()
        self.worker_id = None
        self.pairing_status = {}
        self._model_manager = None
        self._preload_failed, self.npu_available = False, False
        self.loaded_models, self.npu_optimization = {}, {}
        self.task_stats = _WORKER["worker_state"].ThreadSafeStats()
        self.optimized: list[str] = []
        self._register_health_routes()
        self._register_pairing_routes()
        self._register_model_routes()

    async def load_and_optimize_model(self, name, optimization_level):
        self.optimized.append(name)

    def _is_simulated(self, _model_name):
        return True  # no model behind the routes


@pytest.fixture(autouse=True)
def _worker_side(monkeypatch: pytest.MonkeyPatch, tmp_path) -> Iterator[None]:
    """The worker holds the key, keeps its state files under tmp_path and remembers no nonce."""
    monkeypatch.setattr(_caller_auth, "load_service_credentials", lambda _config: ("npu-worker", _KEY))
    monkeypatch.setattr(_caller_auth, "_used_nonces", {})
    monkeypatch.setattr(_pairing, "WORKER_ID_FILE", tmp_path / "id")
    monkeypatch.setattr(_pairing, "PAIRING_STATUS_FILE", tmp_path / "status")
    monkeypatch.setattr(_pairing, "save_worker_id", lambda worker_id: bool((tmp_path / "id").write_text(worker_id)))
    monkeypatch.setattr(_pairing, "save_pairing_status", lambda host, worker_id: None)
    monkeypatch.setattr(_pairing, "get_pairing_status", lambda: {"paired": True, "main_host": "main:1"})
    yield


@pytest.fixture
def backend_key(monkeypatch: pytest.MonkeyPatch):
    """Set the key the backend finds for ``npu-worker``."""

    def _set(key: str | None) -> None:
        async def _lookup() -> str | None:
            return key

        monkeypatch.setattr(pairing, "_npu_worker_key", _lookup)

    _set(_KEY)
    return _set


def _headers(path: str = "/pair", body: bytes = _PAIR_BODY, instance: str = _caller_auth.INSTANCE) -> dict[str, str]:
    return asyncio.run(pairing.pairing_headers(path, body, instance))


def test_the_worker_signs_exactly_like_the_shared_helper():
    fields = ("npu-worker", "POST", "process", "/pair", "a=1&b=2", 1_700_000_000, "nonce", b"\x00body", _KEY)
    assert _caller_auth.expected_request_signature(*fields) == service_signing.request_signature(*fields)


def test_the_worker_and_the_backend_accept_the_same_clock_difference():
    assert _caller_auth.TIMESTAMP_WINDOW == SERVICE_AUTH_TIMESTAMP_WINDOW_DEFAULT


def test_a_pairing_signed_by_the_backend_is_accepted(backend_key):
    worker = _Worker()
    response = TestClient(worker.app).post("/pair", content=_PAIR_BODY, headers=_headers())
    assert response.status_code == 200 and response.json()["success"] is True
    assert worker.worker_id == "w1"


def test_an_unsigned_repair_or_unpair_changes_nothing():
    worker = _Worker()
    worker.worker_id = "mine"
    client = TestClient(worker.app)
    for path, body in (("/pair", _PAIR_BODY), ("/unpair", b"")):
        response = client.post(path, content=body, headers={"Content-Type": "application/json"})
        assert response.status_code == 401, path
        assert "main host" in response.json()["detail"]
    assert worker.worker_id == "mine"


def test_an_unsigned_model_optimization_loads_nothing(backend_key):
    worker = _Worker()
    client = TestClient(worker.app)
    assert client.post("/model/optimize?model_name=m").status_code == 401
    # The query string is signed too: a signature made for no query does not carry one.
    assert client.post("/model/optimize?model_name=m", headers=_headers("/model/optimize", b"")).status_code == 401
    assert worker.optimized == []


def test_a_changed_body_another_path_or_another_key_is_refused(backend_key):
    client = TestClient(_Worker().app)
    other = _PAIR_BODY.replace(b"main:1", b"evil:1")
    assert client.post("/pair", content=other, headers=_headers()).status_code == 401
    assert client.post("/unpair", content=_PAIR_BODY, headers=_headers()).status_code == 401
    backend_key("cd" * 32)
    refused = client.post("/pair", content=_PAIR_BODY, headers=_headers())
    assert refused.status_code == 401 and "npu-worker.env" in refused.json()["detail"]


@pytest.mark.parametrize("changed", [service_signing.NONCE_HEADER, "X-Service-Timestamp"])
def test_the_nonce_and_the_time_are_signed_too(backend_key, changed):
    """Else a captured request could be sent again with a fresh nonce or time."""
    headers = _headers()
    headers[changed] = str(int(headers["X-Service-Timestamp"]) + 1)
    assert TestClient(_Worker().app).post("/pair", content=_PAIR_BODY, headers=headers).status_code == 401


def test_a_signed_request_works_once(backend_key):
    worker = _Worker()
    client = TestClient(worker.app)
    headers = _headers("/unpair", b"")
    assert client.post("/unpair", headers=headers).status_code == 200
    again = client.post("/unpair", headers=headers)
    assert again.status_code == 401 and "already used" in again.json()["detail"]


@pytest.mark.parametrize("offset", [-1, 1])
def test_a_request_outside_the_window_names_the_clocks(backend_key, monkeypatch, offset):
    headers = _headers()
    late = int(headers["X-Service-Timestamp"]) + offset * (_caller_auth.TIMESTAMP_WINDOW + 60)

    class _Clock:
        time = staticmethod(lambda: float(late))

    monkeypatch.setattr(_caller_auth, "time", _Clock)
    response = TestClient(_Worker().app).post("/pair", content=_PAIR_BODY, headers=headers)
    assert response.status_code == 401 and "clocks" in response.json()["detail"]


@pytest.mark.parametrize("timestamp", ["", "soon", "-5", "9" * 5000, "\u00b2".encode("latin-1")])
def test_a_malformed_timestamp_is_refused_not_an_error(backend_key, timestamp):
    headers = {**_headers(), "X-Service-Timestamp": timestamp}
    assert TestClient(_Worker().app).post("/pair", content=_PAIR_BODY, headers=headers).status_code == 401


def test_a_worker_without_a_key_refuses_and_says_which_file_is_missing(backend_key, monkeypatch):
    monkeypatch.setattr(_caller_auth, "load_service_credentials", lambda _config: (None, None))
    response = TestClient(_Worker().app).post("/pair", content=_PAIR_BODY, headers=_headers())
    assert response.status_code == 503 and "npu-worker.env" in response.json()["detail"]
    with pytest.raises(HTTPException) as refused:
        pairing.paired_device_info(httpx.Response(503, json=response.json()))
    assert refused.value.status_code == 400 and "npu-worker.env" in refused.value.detail


def test_every_writing_route_of_pairing_and_models_checks_its_caller():
    """A new POST route next to these fails here until it takes MAIN_HOST_ONLY."""
    checked = {
        route.path: _caller_auth.require_main_host in [dep.call for dep in route.dependant.dependencies]
        for route in _Worker().app.routes
        if "POST" in (getattr(route, "methods", None) or ()) and hasattr(route, "dependant")
    }
    assert checked == {"/pair": True, "/unpair": True, "/model/optimize": True, "/models/load": True}


def test_the_backend_without_a_key_refuses_and_an_older_worker_is_still_paired(backend_key):
    backend_key(None)
    with pytest.raises(HTTPException) as refused:
        _headers()
    assert refused.value.status_code == 400 and "npu-worker.env" in refused.value.detail
    assert _headers(instance="") == {"Content-Type": "application/json"}
    assert "update the worker" in pairing.upgrade_notice("")
    assert pairing.upgrade_notice("process") == ""


def test_a_request_for_another_worker_or_an_earlier_run_is_refused(backend_key):
    """All workers hold the same key, so the signature names the process it is for."""
    response = TestClient(_Worker().app).post("/pair", content=_PAIR_BODY, headers=_headers(instance="another process"))
    assert response.status_code == 401


def test_a_signed_model_optimization_with_its_query_is_accepted():
    worker, now, query = _Worker(), int(time.time()), "model_name=m"
    fields = ("npu-worker", "POST", _caller_auth.INSTANCE, "/model/optimize", query, now, "once", b"", _KEY)
    headers = {
        "X-Service-Timestamp": str(now),
        service_signing.NONCE_HEADER: "once",
        service_signing.REQUEST_SIGNATURE_HEADER: service_signing.request_signature(*fields),
    }
    assert TestClient(worker.app).post(f"/model/optimize?{query}", headers=headers).status_code == 200
    assert worker.optimized == ["m"]


@pytest.mark.parametrize("stored", [_KEY, _KEY.encode("utf-8")])
def test_the_backend_reads_the_npu_workers_key_from_the_main_database(monkeypatch, stored):
    asked = []

    class _Redis:
        async def get(self, name):
            asked.append(name)
            return stored

    async def _client(database):
        asked.append(database)
        return _Redis()

    monkeypatch.setattr(pairing, "get_async_redis_client", _client)
    assert asyncio.run(pairing._npu_worker_key()) == _KEY
    assert asked == ["main", "service:key:npu-worker"]


def test_without_redis_the_backend_says_so(monkeypatch):
    async def _no_client(database):
        return None

    monkeypatch.setattr(pairing, "get_async_redis_client", _no_client)
    with pytest.raises(HTTPException) as refused:
        asyncio.run(pairing._npu_worker_key())
    assert refused.value.status_code == 503


def test_a_malformed_time_window_setting_falls_back(monkeypatch):
    monkeypatch.setenv("AUTH_TIMESTAMP_WINDOW", "five minutes")
    assert _caller_auth._timestamp_window() == SERVICE_AUTH_TIMESTAMP_WINDOW_DEFAULT


def test_a_worker_that_answers_200_with_success_false_is_not_paired():
    answer = httpx.Response(200, json={"success": False, "worker_id": "x", "message": "already paired elsewhere"})
    with pytest.raises(HTTPException) as refused:
        pairing.paired_device_info(answer)
    assert "already paired elsewhere" in refused.value.detail


def test_device_info_is_returned_for_a_successful_pairing():
    assert pairing.paired_device_info(httpx.Response(200, json={"success": True, "device_info": {"d": 1}})) == {"d": 1}
    assert pairing.paired_device_info(httpx.Response(200, json={"success": True, "device_info": None})) == {}


@pytest.fixture
def pairing_flow(monkeypatch, backend_key):
    """Run the backend's whole pairing against the real worker app; returns its result and what it registered."""
    from api import npu_workers

    async def _no_metrics() -> dict:
        return {}

    def _run(worker: _Worker) -> tuple[dict, list]:
        registered: list = []
        worker.measured, worker.device_in_use = _no_metrics, lambda: None
        transport, real_client = httpx.ASGITransport(app=worker.app), httpx.AsyncClient

        async def _register(*args) -> None:
            registered.append(args)

        monkeypatch.setattr(npu_workers, "_register_worker_in_backend", _register)
        monkeypatch.setattr(npu_workers, "get_worker_manager", AsyncMock(return_value=MagicMock()))
        monkeypatch.setattr(npu_workers, "_build_pairing_config", lambda: ({}, "main:1"))
        monkeypatch.setattr(npu_workers.httpx, "AsyncClient", lambda **_kwargs: real_client(transport=transport))
        try:
            return asyncio.run(npu_workers._execute_worker_pairing("http://worker", "", True)), registered
        except HTTPException as refused:
            return {"refused": refused.detail}, registered

    return _run


def test_the_pairing_flow_reads_the_instance_signs_and_registers(pairing_flow):
    worker = _Worker()
    result, registered = pairing_flow(worker)
    assert result["success"] is True and "older version" not in result["message"]
    assert len(registered) == 1 and registered[0][0] == worker.worker_id


def test_a_worker_of_another_host_is_not_registered(pairing_flow):
    worker = _Worker()
    worker.worker_id, worker.pairing_status = "theirs", {"paired": False, "main_host": "other:1"}
    result, registered = pairing_flow(worker)
    assert "already paired with different host" in result["refused"]
    assert registered == [] and worker.worker_id == "theirs"


def test_a_worker_with_an_id_but_no_main_host_can_be_paired(pairing_flow):
    """Starting up gives a worker an id without a pairing."""
    worker = _Worker()
    worker.worker_id = "from-startup"
    result, registered = pairing_flow(worker)
    assert result["success"] is True and len(registered) == 1


def test_the_repair_button_clears_a_pairing_whose_host_is_not_in_the_settings(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(APP_DIR.parent))
    manager_class = importlib.import_module("gui.controllers.config_manager").ConfigManager
    manager = object.__new__(manager_class)  # __init__ points it at the real config folder
    manager.config_dir, manager.config_file = tmp_path, tmp_path / "npu_worker.yaml"
    manager.backup_dir = tmp_path
    manager.config_file.write_text("backend:\n  host: null\n", encoding="utf-8")
    assert manager.get_pairing_status()["paired"] is False
    manager.get_worker_id_file().write_text("w1", encoding="utf-8")
    manager.get_pairing_status_file().write_text('{"paired": true, "main_host": "main:1"}', encoding="utf-8")
    status = manager.get_pairing_status()
    assert status["paired"] is True and status["backend_host"] == "main:1"
    assert manager.clear_pairing()["errors"] == []
    assert manager.get_pairing_status()["paired"] is False and not manager.get_pairing_status_file().exists()
