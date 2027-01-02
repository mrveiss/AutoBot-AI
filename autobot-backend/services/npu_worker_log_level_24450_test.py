# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend's log-level routes run against both workers' real apps (#24450)."""

import logging
import runpy
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from api import npu_workers
from autobot_shared import egress_allowlist
from services import npu_worker_logging, npu_worker_manager, npu_worker_pairing, npu_worker_routing
from testkit.npu_worker_http import container_worker, windows_worker, windows_worker_modules

_URL = "http://worker:1"
_KEY = "ab" * 32


@contextmanager
def _reached(app, listed: bool = True):
    """The backend's routes reach *app* as the worker registered under *_URL*.

    The egress guard learns of it from the registry, as it does in the product; ``listed=False`` leaves it out.
    """
    registered = SimpleNamespace(config=SimpleNamespace(url=_URL))
    manager = SimpleNamespace(
        get_worker=AsyncMock(return_value=registered),
        list_workers=AsyncMock(return_value=[registered] if listed else []),
    )
    # another test's reset drops the registration made at import
    egress_allowlist.register_internal_origin_provider(npu_worker_routing._paired_worker_origins)

    def _client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app))

    npu_worker_manager.get_worker_manager.set_for_test(manager)
    try:
        with (
            patch.object(npu_workers, "get_worker_manager", AsyncMock(return_value=manager)),
            patch.object(npu_worker_logging, "_client", _client),
        ):
            yield
    finally:
        npu_worker_manager.get_worker_manager.set_for_test(None)


@pytest.fixture(autouse=True)
def _root_level():
    """The tests set the root logger's level; put it back."""
    loggers = [logging.getLogger(name) for name in (None, "uvicorn.error", "uvicorn.access")]
    before = [logger.level for logger in loggers]
    loggers[0].setLevel(logging.INFO)
    yield
    for logger, level in zip(loggers, before):
        logger.setLevel(level)


def _keys(monkeypatch, backend_key: str) -> None:
    caller_auth = windows_worker_modules()["worker_caller_auth"]
    monkeypatch.setattr(caller_auth, "load_service_credentials", lambda _config: ("npu-worker", _KEY))
    monkeypatch.setattr(npu_worker_pairing, "_npu_worker_key", AsyncMock(return_value=backend_key))


async def test_the_windows_worker_answers_and_takes_a_signed_change(monkeypatch):
    _keys(monkeypatch, _KEY)
    with _reached(windows_worker().app):
        assert await npu_workers.get_worker_log_level(admin_check=True, worker_id="w1") == {"level": "INFO"}
        changed = await npu_workers.set_worker_log_level(admin_check=True, worker_id="w1", level="debug")
        assert changed == {"level": "DEBUG"}
        assert await npu_workers.get_worker_log_level(admin_check=True, worker_id="w1") == {"level": "DEBUG"}


async def test_the_windows_worker_refuses_a_change_it_cannot_verify(monkeypatch):
    _keys(monkeypatch, "cd" * 32)
    with _reached(windows_worker().app), pytest.raises(HTTPException) as refused:
        await npu_workers.set_worker_log_level(admin_check=True, worker_id="w1", level="DEBUG")

    assert refused.value.status_code == 400
    assert logging.getLogger().level == logging.INFO


async def test_the_container_worker_answers_and_refuses_a_change(monkeypatch, tmp_path):
    server, _ = container_worker(monkeypatch, tmp_path)
    monkeypatch.setattr(npu_worker_pairing, "_npu_worker_key", AsyncMock(return_value=_KEY))
    with _reached(server.app):
        assert await npu_workers.get_worker_log_level(admin_check=True, worker_id="w1") == {"level": "INFO"}
        with pytest.raises(HTTPException) as refused:
            await npu_workers.set_worker_log_level(admin_check=True, worker_id="w1", level="DEBUG")

    assert refused.value.status_code == 400
    assert logging.getLogger().level == logging.INFO


async def test_the_level_can_be_set_on_a_worker_whose_preload_failed(monkeypatch):
    _keys(monkeypatch, _KEY)
    worker = windows_worker()
    worker._preload_failed = True  # /health answers 503
    with _reached(worker.app):
        changed = await npu_workers.set_worker_log_level(admin_check=True, worker_id="w1", level="WARNING")

    assert changed == {"level": "WARNING"}
    assert logging.getLogger("uvicorn.error").level == logging.WARNING
    assert logging.getLogger("uvicorn.access").level == logging.WARNING


@pytest.mark.parametrize("value", ["nan", "inf", "0"])
def test_a_timeout_that_is_no_time_gives_the_default(monkeypatch, value):
    monkeypatch.setenv("AUTOBOT_NPU_LOG_LEVEL_TIMEOUT_SECONDS", value)

    assert runpy.run_path(npu_worker_logging.__file__, run_name="logging_copy")["_TIMEOUT_S"] == 5.0


@pytest.mark.parametrize("call", ["read", "set"])
async def test_a_worker_without_the_route_is_said_to_be_too_old(monkeypatch, call):
    older = FastAPI()

    @older.get("/health")
    async def health():
        return {"status": "healthy"}

    monkeypatch.setattr(npu_worker_pairing, "_npu_worker_key", AsyncMock(return_value=_KEY))
    with _reached(older), pytest.raises(HTTPException) as refused:
        if call == "read":
            await npu_workers.get_worker_log_level(admin_check=True, worker_id="w1")
        else:
            await npu_workers.set_worker_log_level(admin_check=True, worker_id="w1", level="DEBUG")

    assert refused.value.status_code == 400 and "too old" in str(refused.value.detail)


async def test_a_worker_without_its_key_has_its_reason_passed_on(monkeypatch):
    _keys(monkeypatch, _KEY)
    caller_auth = windows_worker_modules()["worker_caller_auth"]
    monkeypatch.setattr(caller_auth, "load_service_credentials", lambda _config: (None, None))
    with _reached(windows_worker().app), pytest.raises(HTTPException) as refused:
        await npu_workers.set_worker_log_level(admin_check=True, worker_id="w1", level="DEBUG")

    assert refused.value.status_code == 400 and "Copy the backend's npu-worker.env" in str(refused.value.detail)


async def test_an_address_the_registry_does_not_hold_is_sent_nothing(monkeypatch):
    _keys(monkeypatch, _KEY)
    with _reached(windows_worker().app, listed=False), pytest.raises(HTTPException) as refused:
        await npu_workers.set_worker_log_level(admin_check=True, worker_id="w1", level="DEBUG")

    assert refused.value.status_code == 500
    assert logging.getLogger().level == logging.INFO
