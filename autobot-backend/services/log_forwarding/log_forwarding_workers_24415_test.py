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

import pytest

from services.log_forwarding import status, store
from services.log_forwarding.changes import merged_destination
from services.log_forwarding.destination_config import DestinationConfig, DestinationType
from services.log_forwarding.service import LogForwarder


class _NoSources:
    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


def _destination(name: str) -> DestinationConfig:
    return DestinationConfig(name=name, type=DestinationType.FILE, file_path=f"{name}.log", batch_timeout=0.1)


def _worker(tmp_path, service_start: str | None = "start-1") -> LogForwarder:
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


async def test_an_unsaved_stop_keeps_others_from_taking_over_and_is_saved_when_it_can_be(tmp_path, monkeypatch) -> None:
    first, second = await _forwarding_pair(tmp_path)

    def _full_disk(*_args) -> None:
        raise OSError("no space")

    with monkeypatch.context() as broken:
        broken.setattr(store, "update_saved", _full_disk)
        assert not await first.request_stop()
        await first.tick()
        await second.tick()
        assert not first.running and not second.running
    await first.tick()

    assert (await _saved(tmp_path))["forwarding"] is False
    await second.tick()
    assert not second.running


async def test_taking_the_last_destination_away_stops_and_saving_one_later_sends_nothing(tmp_path) -> None:
    first, second = await _forwarding_pair(tmp_path)

    assert await second.remove_destination("a") is True
    await first.tick()
    await second.save_destination("b", lambda _existing: _destination("b"))
    await first.tick()

    assert not first.running and (await _saved(tmp_path))["forwarding"] is False


async def test_a_start_from_the_command_line_holds_when_a_worker_restarts(tmp_path) -> None:
    backend = _worker(tmp_path)
    await backend.tick()
    terminal = _worker(tmp_path, None)
    await terminal.save_destination("a", lambda _existing: _destination("a"))
    assert await terminal.request_start()
    await terminal.close()

    restarted = _worker(tmp_path)
    await restarted.tick()

    assert restarted.running
    await restarted.close()


async def test_every_worker_answers_with_the_same_numbers_and_keeps_a_test_result(tmp_path) -> None:
    first, second = await _forwarding_pair(tmp_path)
    await second.test_destinations(only="a")

    numbers, _ = await first.views()
    assert numbers["a"]["healthy"]

    await first.request_stop()
    numbers, queued = await second.views()

    assert numbers["a"]["healthy"] and numbers["a"]["sent_count"] == 0 and queued == 0


def _full_disk(*_args) -> None:
    raise OSError("no space")


async def test_an_unsaved_stop_takes_the_lock_once_its_holder_is_gone(tmp_path, monkeypatch) -> None:
    first, second = await _forwarding_pair(tmp_path)
    third = _worker(tmp_path)
    await third.tick()
    monkeypatch.setattr(store, "update_saved", _full_disk)

    assert not await second.request_stop()
    await first.close()
    await second.tick()
    await third.tick()

    assert not second.running and not third.running
    await second.close()


async def test_an_unsaved_stop_gives_way_to_a_later_start_but_not_to_an_older_file(tmp_path, monkeypatch) -> None:
    first, second = await _forwarding_pair(tmp_path)
    with monkeypatch.context() as broken:
        broken.setattr(store, "update_saved", _full_disk)
        assert not await first.request_stop()
    assert await second.request_start()
    await first.tick()
    assert (await _saved(tmp_path))["forwarding"] is True

    with monkeypatch.context() as broken:
        broken.setattr(store, "update_saved", _full_disk)
        assert not await first.request_stop()
    older = {**await _saved(tmp_path), "order": 0}
    await asyncio.to_thread((tmp_path / "log_forwarding.json").write_text, json.dumps(older), encoding="utf-8")
    await first.tick()

    assert (await _saved(tmp_path))["forwarding"] is False


async def test_a_status_file_that_cannot_be_written_does_not_fail_a_save(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(status, "forget_status", _full_disk)

    await _worker(tmp_path).save_destination("a", lambda _existing: _destination("a"))

    assert [raw["name"] for raw in (await _saved(tmp_path))["destinations"]] == ["a"]


def _no_access(*_args):
    raise PermissionError("no access")


@pytest.mark.parametrize("step", ["saved_version", "read_saved"])
async def test_settings_that_cannot_be_read_stop_the_forwarding(tmp_path, monkeypatch, step: str) -> None:
    first = _worker(tmp_path)
    await first.tick()
    await first.save_destination("a", lambda _existing: _destination("a"))
    assert await first.request_start()
    await asyncio.to_thread(store.update_saved, first.config_path, lambda data: data.update(auto_start=False))

    with monkeypatch.context() as broken:
        broken.setattr(store, step, _no_access)
        await first.tick()
        assert not first.running
    await first.tick()

    assert first.running  # readable again, without a change to the file
    await first.close()


async def test_a_stop_saved_while_the_lock_is_taken_holds(tmp_path, monkeypatch) -> None:
    first, second = await _forwarding_pair(tmp_path)
    await first.close()
    take, started = store.take_forwarding_lock, []

    def _stopped_meanwhile(path):
        store.update_saved(path, lambda data: data.update(forwarding=False))
        return take(path)

    async def _start() -> None:
        started.append(True)

    monkeypatch.setattr(store, "take_forwarding_lock", _stopped_meanwhile)
    monkeypatch.setattr(second._sources, "start", _start)
    await second.tick()

    assert not second.running and not started
    assert await asyncio.to_thread(take, second.config_path) is not None  # the lock was given up


async def test_an_unsaved_stop_by_a_worker_that_never_read_the_settings_is_saved(tmp_path, monkeypatch) -> None:
    first, _second = await _forwarding_pair(tmp_path)
    await first.close()
    unread = _worker(tmp_path)

    with monkeypatch.context() as broken:
        broken.setattr(store, "read_saved", _no_access)
        broken.setattr(store, "update_saved", _no_access)
        assert not await unread.request_stop()
    await unread.tick()

    assert (await _saved(tmp_path))["forwarding"] is False


async def test_a_saved_unknown_value_stops_only_its_own_destination_and_says_why(tmp_path) -> None:
    good = {"name": "good", "type": "file", "file_path": "good.log"}
    odd = {"name": "odd", "type": "syslog", "url": "collector.example", "syslog_protocol": "tcp-tls"}
    far = {"name": "far", "type": "syslog", "url": "collector.example", "scope": "per-host"}
    path = tmp_path / "log_forwarding.json"
    await asyncio.to_thread(path.write_text, json.dumps({"destinations": [good, odd, far]}), encoding="utf-8")
    worker = _worker(tmp_path)
    await worker.tick()
    assert await worker.request_start()

    assert set(worker._workers) == {"good"}
    assert await worker.test_destinations(only="odd") == {"odd": False}
    numbers, _ = await worker.views()
    assert "syslog_protocol is not known" in numbers["odd"]["last_error"]
    assert "scope is not known" in numbers["far"]["last_error"]
    assert worker.destinations["odd"].config.to_dict_sanitized()["syslog_protocol"] is None
    await worker.save_destination("odd", lambda existing: merged_destination(existing, {"enabled": False}))
    assert (await _saved(tmp_path))["destinations"][1]["syslog_protocol"] == "tcp-tls"
    await worker.save_destination("odd", lambda existing: merged_destination(existing, {"syslog_protocol": "tcp"}))
    assert worker.destinations["odd"].config.problem is None
    await worker.close()
