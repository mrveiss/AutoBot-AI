# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the forwarder does with levels, retries, outages, rotation, egress and its settings file (#24415)."""

from __future__ import annotations

import asyncio
import json
import os

import pytest

from autobot_shared.eventually import eventually
from services.log_forwarding import http_destinations, settings
from services.log_forwarding.base import LogDestination
from services.log_forwarding.destination_config import DestinationConfig, DestinationType
from services.log_forwarding.entry import ForwardedEntry
from services.log_forwarding.factory import create_destination
from services.log_forwarding.service import ForwardingConfigError, LogForwarder
from services.log_forwarding.sources import FileTail


class _NoSources:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class _Recorder(LogDestination):
    """Fails its first ``fail`` sends, then records."""

    def __init__(self, fail: int = 0, **settings_):
        config = {"name": "rec", "type": DestinationType.SYSLOG, "url": "collector.example", "batch_timeout": 0.1}
        super().__init__(DestinationConfig(**{**config, "retry_delay": 0.01, **settings_}))
        self.fail, self.attempts, self.got = fail, 0, []

    async def _deliver(self, entries) -> None:
        self.attempts += 1
        if self.attempts <= self.fail:
            raise ConnectionRefusedError()
        self.got.extend(e.message for e in entries)

    async def _probe(self) -> bool:
        return True


def _forwarder(tmp_path, destination: LogDestination) -> LogForwarder:
    made = LogForwarder(config_path=str(tmp_path / "log_forwarding.json"), sources=_NoSources())
    made.destinations[destination.config.name] = destination
    return made


async def test_lines_below_the_minimum_level_are_not_sent_and_a_failed_send_is_retried(tmp_path) -> None:
    destination = _Recorder(fail=2, min_level="Warning")
    forwarder = _forwarder(tmp_path, destination)
    assert await forwarder.start()

    forwarder.queue_log("chatter", level="info")
    forwarder.queue_log("broken", level="ERROR")
    await eventually(lambda: "broken" in destination.got)
    await forwarder.stop()

    assert "chatter" not in destination.got
    assert destination.attempts == 3 and destination.stats["failed_count"] == 0


async def test_a_destination_that_is_down_holds_a_bounded_number_of_lines(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "QUEUE_SIZE", 5)
    destination = _Recorder(fail=1000, retry_count=0)
    forwarder = _forwarder(tmp_path, destination)
    assert await forwarder.start()

    for number in range(100):
        forwarder.queue_log(f"line {number}")

    assert forwarder.queue_size <= 5
    await forwarder.stop()
    assert destination.stats["failed_count"] >= 95


async def test_a_destination_added_while_running_gets_lines(tmp_path) -> None:
    forwarder = _forwarder(tmp_path, _Recorder())
    assert await forwarder.start()
    await forwarder.add_destination(DestinationConfig(name="more", type=DestinationType.FILE, file_path="a.log"))

    forwarder.queue_log("after")
    await eventually(lambda: "after" in forwarder.destinations["rec"].got)
    await forwarder.stop()

    assert forwarder.destinations["more"].stats["sent_count"] == 1


async def test_only_one_of_two_processes_forwards_and_either_can_stop_it(tmp_path) -> None:
    first, second = _forwarder(tmp_path, _Recorder()), _forwarder(tmp_path, _Recorder())

    assert await first.start()
    assert not await second.start()
    assert await second.is_forwarding()

    await second.request_stop()
    await eventually(lambda: not first.running)


async def test_a_settings_file_that_cannot_be_read_is_not_written_over(tmp_path) -> None:
    path = tmp_path / "log_forwarding.json"
    await asyncio.to_thread(path.write_text, "{not json", encoding="utf-8")
    forwarder = LogForwarder(config_path=str(path), sources=_NoSources())
    await forwarder.load()

    with pytest.raises(ForwardingConfigError):
        await forwarder.add_destination(DestinationConfig(name="n", type=DestinationType.SEQ))

    assert await asyncio.to_thread(path.read_text, encoding="utf-8") == "{not json"


async def test_the_settings_file_is_private_and_keeps_what_it_cannot_read(tmp_path) -> None:
    path = tmp_path / "log_forwarding.json"
    unknown = {"name": "later", "type": "not-a-type-yet"}
    await asyncio.to_thread(path.write_text, json.dumps({"destinations": [unknown]}), encoding="utf-8")
    forwarder = LogForwarder(config_path=str(path), sources=_NoSources())
    await forwarder.load()
    await forwarder.save()

    saved = json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8"))
    assert saved["destinations"] == [unknown]
    assert (await asyncio.to_thread(os.stat, path)).st_mode & 0o777 == 0o600


async def test_no_line_is_lost_when_the_log_is_rotated(tmp_path) -> None:
    log, old = tmp_path / "backend.log", tmp_path / "backend.log.1"

    def _scenario() -> list:
        log.write_text("before the start\n", encoding="utf-8")
        tail = FileTail(log)
        tail.open()
        with open(log, "a", encoding="utf-8") as handle:
            handle.write("one\ntw")
        seen = tail.read_lines()
        with open(log, "a", encoding="utf-8") as handle:
            handle.write("o\nlast of the old\n")
        log.rename(old)
        log.write_text("first of the new\n", encoding="utf-8")
        for _ in range(4):
            seen += tail.read_lines()
        tail.close()
        return seen

    assert await asyncio.to_thread(_scenario) == ["one", "two", "last of the old", "first of the new"]


@pytest.mark.parametrize("url", ["http://127.0.0.1:9", "http://169.254.169.254", "http://192.0.2.10"])
async def test_an_http_destination_is_held_to_the_egress_policy(monkeypatch, url: str) -> None:
    monkeypatch.setattr(http_destinations, "instance_host_egress", lambda: False)
    destination = create_destination(DestinationConfig(name="w", type=DestinationType.WEBHOOK, url=url))

    sent = await destination.send([ForwardedEntry.build("line", "Information", "test", None)])

    assert not sent
    assert "egress policy" in destination.stats["last_error"]


async def test_credentials_are_masked_before_a_line_leaves() -> None:
    secret = "x" * 12

    entry = ForwardedEntry.build(f"token={secret}", "info", "test", {"password": secret, "user": "ada"})

    assert secret not in entry.message
    assert secret not in str(entry.properties)
    assert entry.properties["user"] == "ada" and entry.level == "Information"
