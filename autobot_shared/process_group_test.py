# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A process group that survives SIGKILL is never reported as stopped (#19898). Nothing real is signalled."""

from __future__ import annotations

import signal
from types import SimpleNamespace

import pytest

from autobot_shared import process_group


def _stubbed(monkeypatch, tmp_path, *, dies: bool, threads: str = "S") -> list[int]:
    """*threads*: the state letter of each thread the fake ``/proc`` lists for group 4242."""
    sent: list[int] = []
    for tid, state in enumerate(threads, start=4242):
        stat = tmp_path / str(tid) / "task" / str(tid) / "stat"
        stat.parent.mkdir(parents=True)
        stat.write_text(f"{tid} (a (b) c) {state} 1 4242 4242 0", encoding="utf-8")
    monkeypatch.setattr(process_group, "_PROC", tmp_path)
    monkeypatch.setattr(process_group.os, "killpg", lambda pgid, sig: sent.append(sig))
    monkeypatch.setattr(process_group, "_wait_until_dead", lambda pgid, reap, timeout_s: False)
    monkeypatch.setattr(process_group, "process_group_is_dead", lambda pgid: dies)
    return sent


def _process() -> SimpleNamespace:
    return SimpleNamespace(pid=4242, poll=lambda: None)


def test_a_group_alive_after_sigkill_raises(monkeypatch, tmp_path) -> None:
    sent = _stubbed(monkeypatch, tmp_path, dies=False)
    with pytest.raises(process_group.ProcessGroupSurvivedError) as raised:
        process_group.stop_process_group(_process(), grace_s=0)
    assert raised.value.pgid == 4242
    assert sent == [signal.SIGTERM, signal.SIGKILL]


def test_a_group_gone_by_the_last_check_is_a_success(monkeypatch, tmp_path) -> None:
    _stubbed(monkeypatch, tmp_path, dies=True)
    assert process_group.stop_process_group(_process(), grace_s=0) is True


def test_a_group_of_zombies_only_is_a_success(monkeypatch, tmp_path) -> None:
    _stubbed(monkeypatch, tmp_path, dies=False, threads="ZZ")
    assert process_group.stop_process_group(_process(), grace_s=0) is True


def test_one_thread_still_running_beside_a_zombie_is_a_survivor(monkeypatch, tmp_path) -> None:
    _stubbed(monkeypatch, tmp_path, dies=False, threads="ZD")
    with pytest.raises(process_group.ProcessGroupSurvivedError):
        process_group.stop_process_group(_process(), grace_s=0)


def test_a_group_is_stopped_by_its_id(monkeypatch, tmp_path) -> None:
    sent = _stubbed(monkeypatch, tmp_path, dies=False)
    with pytest.raises(process_group.ProcessGroupSurvivedError):
        process_group.stop_process_group_id(4242, grace_s=0)
    assert sent == [signal.SIGTERM, signal.SIGKILL]


@pytest.mark.parametrize("pgid", [0, 1, -5])
def test_an_id_that_is_not_a_group_of_ours_is_never_signalled(monkeypatch, tmp_path, pgid) -> None:
    sent = _stubbed(monkeypatch, tmp_path, dies=False)
    with pytest.raises(ValueError):
        process_group.stop_process_group_id(pgid)
    assert sent == []


def test_a_thread_that_cannot_be_read_may_still_run(monkeypatch, tmp_path) -> None:
    """A read refused for any reason but "gone" must not make the group look like zombies only."""
    _stubbed(monkeypatch, tmp_path, dies=False, threads="Z")
    (tmp_path / "9" / "task" / "9" / "stat").mkdir(parents=True)  # reading a directory raises OSError
    with pytest.raises(process_group.ProcessGroupSurvivedError):
        process_group.stop_process_group(_process(), grace_s=0)


def _fake_proc(monkeypatch, tmp_path, *, name: str = "a ) (b) c", ticks: str = "123456789") -> None:
    (tmp_path / "sys/kernel/random").mkdir(parents=True)
    (tmp_path / "sys/kernel/random/boot_id").write_text("this-boot\n", encoding="utf-8")
    (tmp_path / "4242").mkdir()
    fields = ["S"] + ["0"] * 18 + [ticks, "0"]  # field 3 onwards, so the ticks are field 22
    (tmp_path / "4242/stat").write_text(f"4242 ({name}) {' '.join(fields)}\n", encoding="utf-8")
    monkeypatch.setattr(process_group, "_PROC", tmp_path)


def test_a_start_id_is_the_boot_and_the_ticks(monkeypatch, tmp_path) -> None:
    """The command name may hold spaces and parentheses."""
    _fake_proc(monkeypatch, tmp_path)

    assert process_group.process_start_id(4242) == "this-boot:123456789"


@pytest.mark.parametrize("missing", ["4242/stat", "sys/kernel/random/boot_id"])
def test_there_is_no_start_id_where_proc_cannot_tell(monkeypatch, tmp_path, missing) -> None:
    _fake_proc(monkeypatch, tmp_path)
    (tmp_path / missing).unlink()

    assert process_group.process_start_id(4242) is None
