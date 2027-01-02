# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A destination made through the API gets a log line, and answers carry no credential (#24415)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI

import api.log_forwarding as api
from auth_middleware import check_admin_permission
from autobot_shared.eventually import eventually
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER
from services.log_forwarding import store
from services.log_forwarding.service import LogForwarder
from services.log_forwarding.sources import LogSources


@pytest.fixture
async def forwarder(monkeypatch, tmp_path):
    """The API's forwarder on a temporary settings file, reading a temporary log directory only."""
    logs = tmp_path / "logs"
    await asyncio.to_thread(logs.mkdir)
    sources = LogSources(lambda *line: made.queue_log(*line), logs_dir=logs, containers=False)
    made = LogForwarder(config_path=str(tmp_path / "log_forwarding.json"), sources=sources)
    monkeypatch.setattr(api, "_forwarder", made)
    yield made
    await made.close()


def _client() -> httpx.AsyncClient:
    app = FastAPI()
    app.include_router(api.router, prefix="/log-forwarding")
    app.dependency_overrides[check_admin_permission] = lambda: True
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def _append(path, text: str) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(text)


async def test_a_line_written_to_the_log_reaches_the_destination_made_through_the_api(forwarder, tmp_path) -> None:
    received = bytearray()

    async def _collect(reader, writer) -> None:
        while data := await reader.read(4096):
            received.extend(data)
        writer.close()

    receiver = await asyncio.start_server(_collect, "127.0.0.1", 0)
    port = receiver.sockets[0].getsockname()[1]
    body = {"name": "local", "type": "syslog", "url": f"127.0.0.1:{port}", "syslog_protocol": "tcp"}
    secret = "x" * 12
    async with receiver, _client() as client:
        assert (await client.post("/log-forwarding/destinations", json={**body, "batch_size": 1})).status_code == 200
        assert (await client.post("/log-forwarding/start")).json() == {"message": "Log forwarding service started"}

        await asyncio.to_thread(_append, tmp_path / "logs" / "backend.log", f"ERROR disk full password={secret}\n")

        await eventually(lambda: b"disk full" in received)
    assert secret.encode() not in received


async def test_nothing_starts_without_a_destination(forwarder) -> None:
    async with _client() as client:
        answer = (await client.post("/log-forwarding/start")).json()

    assert answer == {"message": "Not started: no enabled destination has an address"}
    assert not forwarder.running


async def test_no_answer_carries_any_part_of_a_credential(forwarder) -> None:
    key, password = "k" * 20, "p" * 12
    body = {
        "name": "seq",
        "type": "seq",
        "url": f"https://user:{password}@logs.example",
        "api_key": key,
        "password": password,
    }
    async with _client() as client:
        created = await client.post("/log-forwarding/destinations", json=body)
        listed = await client.get("/log-forwarding/destinations")
        # The page sends the masked address back on save; the stored one must survive that.
        shown = listed.json()[0]["url"]
        updated = await client.put("/log-forwarding/destinations/seq", json={"url": shown, "index": None})
        edited = await client.put("/log-forwarding/destinations/seq", json={"url": shown.replace("logs.", "other.")})
        unbounded = await client.put("/log-forwarding/destinations/seq", json={"batch_size": 0})

    for answer in (created, listed, updated):
        assert answer.status_code == 200
        assert key[-4:] not in answer.text and password not in answer.text
    assert edited.status_code == 400 and unbounded.status_code == 422
    assert listed.json()[0]["api_key_masked"] == REDACTED_PLACEHOLDER and not listed.json()[0]["healthy"]
    stored = forwarder.destinations["seq"].config
    assert stored.url == body["url"] and stored.api_key == key and stored.index == "autobot-logs"


async def test_a_file_destination_outside_the_forwarded_folder_is_refused(forwarder, tmp_path) -> None:
    body = {"name": "f", "type": "file", "file_path": str(tmp_path / "elsewhere.log")}
    async with _client() as client:
        answer = await client.post("/log-forwarding/destinations", json=body)

    assert answer.status_code == 400
    assert forwarder.destinations == {}


@pytest.mark.parametrize("choice", [{"syslog_protocol": "tcp-tls"}, {"scope": "per-host"}], ids=["protocol", "scope"])
async def test_an_unknown_protocol_or_scope_is_refused(forwarder, choice: dict) -> None:
    body = {"name": "s", "type": "syslog", "url": "collector.example"}
    async with _client() as client:
        refused = await client.post("/log-forwarding/destinations", json={**body, **choice})
        assert (await client.post("/log-forwarding/destinations", json=body)).status_code == 200
        changed = await client.put("/log-forwarding/destinations/s", json=choice)

    assert (refused.status_code, changed.status_code) == (422, 422)
    saved = forwarder.destinations["s"].config
    assert (saved.scope.value, saved.syslog_protocol.value) == ("global", "udp")


async def test_an_unknown_saved_scope_is_null_in_the_list_and_in_the_status(forwarder, tmp_path) -> None:
    saved = {"destinations": [{"name": "s", "type": "syslog", "url": "collector.example", "scope": "per-host"}]}
    path = tmp_path / "log_forwarding.json"
    await asyncio.to_thread(path.write_text, json.dumps(saved), encoding="utf-8")
    async with _client() as client:
        listed = (await client.get("/log-forwarding/destinations")).json()
        status = (await client.get("/log-forwarding/status")).json()["destinations"]

    assert [item["scope"] for item in listed + status] == [None, None]


def _no_access(*_args):
    raise PermissionError("no access")


async def test_stop_works_while_the_settings_cannot_be_looked_at(forwarder, monkeypatch, tmp_path) -> None:
    body = {"name": "s", "type": "syslog", "url": "127.0.0.1:9"}
    async with _client() as client:
        assert (await client.post("/log-forwarding/destinations", json=body)).status_code == 200
        assert (await client.post("/log-forwarding/start")).status_code == 200
        assert forwarder.running
        with monkeypatch.context() as broken:
            broken.setattr(store, "saved_version", _no_access)
            broken.setattr(store, "update_saved", _no_access)
            answer = await client.post("/log-forwarding/stop")
            assert answer.status_code == 200 and "could not be saved" in answer.json()["message"]
            assert not forwarder.running

    await eventually(lambda: forwarder._unsaved_stop is None)  # saved by the retry
    assert not (await asyncio.to_thread(store.read_saved, tmp_path / "log_forwarding.json"))["forwarding"]
