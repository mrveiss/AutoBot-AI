# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The log scripts send to Seq through the pooled client, with their own headers and limits (#12979)."""

from __future__ import annotations

import asyncio
import importlib.util
import threading
from contextlib import asynccontextmanager
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from repo_tests._paths import repo_root

_SCRIPTS = "autobot-infrastructure/shared/scripts"
_SEQ = "http://seq.invalid"


def _load(monkeypatch, name: str) -> ModuleType:
    """Import one script by path, with its own directory on the path as when it is run."""
    folder = repo_root() / _SCRIPTS
    monkeypatch.syspath_prepend(str(folder))
    spec = importlib.util.spec_from_file_location(f"pooled_requests_{name}", folder / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pooled(monkeypatch, module: ModuleType, status: int) -> list:
    """Replace the script's pooled client; return the list its requests are recorded in."""
    calls: list = []
    response = MagicMock(status=status, text=AsyncMock(return_value="refused"))

    @asynccontextmanager
    async def tracked_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        yield response

    monkeypatch.setattr(module, "get_http_client", lambda: SimpleNamespace(tracked_request=tracked_request))
    return calls


async def test_the_aggregator_posts_with_its_headers_and_five_seconds(monkeypatch) -> None:
    module = _load(monkeypatch, "comprehensive_log_aggregator")
    calls = _pooled(monkeypatch, module, 201)
    await module.ComprehensiveLogAggregator.send_to_seq(SimpleNamespace(seq_url=_SEQ), "message")
    ((method, url, kwargs),) = calls
    assert (method, url) == ("POST", f"{_SEQ}/api/events/raw")
    assert kwargs["headers"]["User-Agent"] == "AutoBot-LogAggregator/1.0"
    assert kwargs["timeout"].total == 5 and '"@mt": "message"' in kwargs["data"]


async def test_the_aggregator_sends_from_a_monitoring_thread_on_the_loop_that_started_it(monkeypatch) -> None:
    module = _load(monkeypatch, "comprehensive_log_aggregator")
    sent_on: list = []
    sent = asyncio.Event()

    async def send_to_seq(message: str, **_kwargs) -> None:
        sent_on.append((message, asyncio.get_running_loop()))
        sent.set()

    aggregator = SimpleNamespace(send_to_seq=send_to_seq, _loop=asyncio.get_running_loop())
    thread = threading.Thread(
        target=module.ComprehensiveLogAggregator._send_from_thread, args=(aggregator, "line"), kwargs={"level": "Error"}
    )
    thread.start()
    await asyncio.wait_for(sent.wait(), 5)
    thread.join()
    assert sent_on == [("line", asyncio.get_running_loop())]


@pytest.mark.parametrize("status, sent", [(201, True), (403, False)])
async def test_the_forwarder_sends_its_key_on_this_request_and_follows_no_redirect(monkeypatch, status, sent) -> None:
    module = _load(monkeypatch, "seq_log_forwarder")
    calls = _pooled(monkeypatch, module, status)
    forwarder = SimpleNamespace(seq_url=_SEQ, api_key="sample")  # pragma: allowlist secret
    assert await module.SeqLogForwarder.send_log_to_seq(forwarder, "message") is sent
    ((method, url, kwargs),) = calls
    assert (method, url) == ("POST", f"{_SEQ}/api/events/raw")
    assert kwargs["headers"]["X-Seq-ApiKey"] == forwarder.api_key
    assert kwargs["allow_redirects"] is False
    assert kwargs["timeout"] is aiohttp.client.DEFAULT_TIMEOUT


async def test_the_forwarder_connection_check_reads_the_status(monkeypatch) -> None:
    module = _load(monkeypatch, "seq_log_forwarder")
    calls = _pooled(monkeypatch, module, 200)
    assert await module.SeqLogForwarder.check_seq_connection(SimpleNamespace(seq_url=_SEQ)) is True
    ((method, url, kwargs),) = calls
    assert (method, url) == ("GET", f"{_SEQ}/api")
    assert "headers" not in kwargs and kwargs["timeout"] is aiohttp.client.DEFAULT_TIMEOUT
