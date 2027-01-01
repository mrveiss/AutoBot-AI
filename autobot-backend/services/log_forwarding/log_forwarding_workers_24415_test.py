# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Several worker processes on one settings file: who forwards, and that a stop holds (#24415).

Each ``LogForwarder`` here stands for one worker; the locks are per open file, so they behave as between
processes. ``service_start`` is what one start of the service gives every worker.
"""

from __future__ import annotations

import asyncio
import json

from services.log_forwarding.destination_config import DestinationConfig, DestinationType
from services.log_forwarding.service import LogForwarder


class _NoSources:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


def _destination(name: str) -> DestinationConfig:
    return DestinationConfig(name=name, type=DestinationType.FILE, file_path=f"{name}.log", batch_timeout=0.1)


def _worker(tmp_path, service_start: str = "start-1") -> LogForwarder:
    path = str(tmp_path / "log_forwarding.json")
    return LogForwarder(config_path=path, sources=_NoSources(), service_start=service_start)


async def _saved(tmp_path) -> dict:
    return json.loads(await asyncio.to_thread((tmp_path / "log_forwarding.json").read_text, encoding="utf-8"))


async def _forwarding_pair(tmp_path) -> tuple[LogForwarder, LogForwarder]:
    first, second = _worker(tmp_path), _worker(tmp_path)
    await first.tick()
    await first.save_destination("a", lambda _existing: _destination("a"))
    assert await first.request_start()
    await second.tick()
    assert first.running and not second.running
    return first, second


async def test_another_worker_takes_over_when_the_forwarding_one_is_gone(tmp_path) -> None:
    first, second = await _forwarding_pair(tmp_path)

    await first.close()
    await second.tick()

    assert second.running
    await second.close()


async def test_a_restarted_worker_does_not_undo_a_stop_but_a_restarted_service_auto_starts(tmp_path) -> None:
    first = _worker(tmp_path)
    await first.save_destination("a", lambda _existing: _destination("a"))
    await first.set_auto_start(True)
    await first.tick()
    assert await first.request_start()
    await first.request_stop()
    await first.close()

    restarted = _worker(tmp_path)
    await restarted.tick()
    assert not restarted.running

    after_service_restart = _worker(tmp_path, "start-2")
    await after_service_restart.tick()
    assert after_service_restart.running
    await after_service_restart.close()


async def test_without_auto_start_a_restarted_service_does_not_forward(tmp_path) -> None:
    first, second = await _forwarding_pair(tmp_path)
    await first.close()
    await second.close()

    after_service_restart = _worker(tmp_path, "start-2")
    await after_service_restart.tick()

    assert not after_service_restart.running
    assert (await _saved(tmp_path))["forwarding"] is False


async def test_two_saves_at_once_keep_both(tmp_path) -> None:
    first, second = _worker(tmp_path), _worker(tmp_path)

    await asyncio.gather(
        first.save_destination("a", lambda _existing: _destination("a")),
        second.save_destination("b", lambda _existing: _destination("b")),
    )

    assert {raw["name"] for raw in (await _saved(tmp_path))["destinations"]} == {"a", "b"}


async def test_a_stop_sent_to_a_worker_that_does_not_forward_shows_at_once_and_holds(tmp_path) -> None:
    first, second = await _forwarding_pair(tmp_path)

    assert await second.request_stop()

    assert not await second.is_forwarding()
    await first.tick()
    assert not first.running


async def test_with_an_unreadable_settings_file_a_stop_still_stops_and_nothing_takes_over(tmp_path) -> None:
    first, second = await _forwarding_pair(tmp_path)
    await asyncio.to_thread((tmp_path / "log_forwarding.json").write_text, "{not json", encoding="utf-8")

    assert not await first.request_stop()
    await second.tick()

    assert not first.running and not second.running
    assert await asyncio.to_thread((tmp_path / "log_forwarding.json").read_text, encoding="utf-8") == "{not json"


async def test_the_settings_file_is_private_and_keeps_what_it_cannot_read(tmp_path) -> None:
    path = tmp_path / "log_forwarding.json"
    unknown = {"name": "later", "type": "not-a-type-yet"}
    await asyncio.to_thread(path.write_text, json.dumps({"destinations": [unknown]}), encoding="utf-8")

    await _worker(tmp_path).save_destination("a", lambda _existing: _destination("a"))

    assert (await _saved(tmp_path))["destinations"][0] == unknown
    assert (await asyncio.to_thread(path.stat)).st_mode & 0o777 == 0o600
