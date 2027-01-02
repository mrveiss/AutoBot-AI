# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the shared atomic write and dry-run report (#18964)."""

import os
import stat
import threading
from pathlib import Path

import pytest

from autobot_shared.generated_file_output import exclusive_file_lock, report_output, write_atomically


def test_write_atomically_replaces_content_and_keeps_the_mode(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o600)
    write_atomically(target, "new")
    assert target.read_text(encoding="utf-8") == "new"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_write_atomically_gives_a_new_file_the_default_mode(tmp_path: Path) -> None:
    target = tmp_path / "b.txt"
    write_atomically(target, "fresh")
    assert target.read_text(encoding="utf-8") == "fresh"
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_write_atomically_failure_leaves_the_original_and_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "c.txt"
    target.write_text("original", encoding="utf-8")

    def _boom(*_args, **_kwargs):
        raise OSError("simulated crash before the rename")

    monkeypatch.setattr(os, "replace", _boom)
    with pytest.raises(OSError):
        write_atomically(target, "corrupted")
    assert target.read_text(encoding="utf-8") == "original"
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.parametrize(
    ("existing", "apply_changes", "expected"),
    [
        (None, False, "Would write"),
        (None, True, "Wrote"),
        ("same", True, "(unchanged)"),
        ("different", False, "existing file would be replaced"),
    ],
)
def test_report_output_describes_each_case(
    tmp_path: Path, capsys: pytest.CaptureFixture, existing, apply_changes, expected
) -> None:
    target = tmp_path / "d.txt"
    if existing is not None:
        target.write_text(existing, encoding="utf-8")
    report_output(target, "same", apply_changes)
    assert expected in capsys.readouterr().out


def test_a_concurrent_reader_never_sees_an_empty_or_partial_file(tmp_path: Path) -> None:
    """#18482: the live file is replaced by inode, so a reader sees the old content or the new, whole."""
    target = tmp_path / "live.yaml"
    versions = ["a\n" + "y" * 20000 + "\nend-a\n", "b\n" + "z" * 20000 + "\nend-b\n"]
    write_atomically(target, versions[0])
    stop = threading.Event()
    seen: set[str] = set()  # distinct contents only: every read kept was hundreds of MB (#23051)

    def reader() -> None:
        while not stop.is_set():
            seen.add(target.read_text(encoding="utf-8"))

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        for i in range(200):
            write_atomically(target, versions[i % 2])
    finally:
        stop.set()
        thread.join()
    assert seen, "the reader never ran"
    assert all(text in versions for text in seen), "a reader saw an empty or partial file"


def test_write_atomically_fsyncs_before_the_rename(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    order: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: (order.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))[1])
    write_atomically(tmp_path / "d.txt", "data")
    assert order == ["fsync", "replace"]


def test_exclusive_file_lock_is_reentrant_and_excludes_other_threads(tmp_path: Path) -> None:
    target = tmp_path / "locked.yaml"
    entered = threading.Event()
    done = threading.Event()

    def other() -> None:
        with exclusive_file_lock(target):
            entered.set()
        done.set()

    with exclusive_file_lock(target):
        with exclusive_file_lock(target):  # the inner write of a locked read-check-write
            thread = threading.Thread(target=other)
            thread.start()
            assert not entered.wait(0.3), "another thread entered while the lock was held"
    assert done.wait(5)
    thread.join()
    assert (tmp_path / "locked.yaml.lock").exists()
