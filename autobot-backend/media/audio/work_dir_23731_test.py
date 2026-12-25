# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23731: at startup only a decode directory this code made and no process holds is removed."""

import fcntl
import os
from pathlib import Path

import pytest

from media.audio import work_dir


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_MEDIA_WORK_DIR", str(tmp_path))
    return tmp_path


def _folder(root, name, *, lock=True):
    path = root / name
    path.mkdir()
    (path / "audio.wav").write_bytes(b"audio")
    if lock:
        (path / work_dir._LOCK_NAME).touch()
    return path


def test_a_folder_whose_lock_is_free_is_removed(root):
    left = _folder(root, work_dir._PREFIX + "left")
    assert work_dir.remove_abandoned_work_dirs() == 1
    assert not left.exists()


def test_a_folder_whose_lock_is_held_is_kept(root):
    held = _folder(root, work_dir._PREFIX + "held")
    descriptor = os.open(held / work_dir._LOCK_NAME, os.O_RDWR)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        assert work_dir.remove_abandoned_work_dirs() == 0
    finally:
        os.close(descriptor)
    assert (held / "audio.wav").exists()


def test_a_folder_in_use_is_kept(root):
    with work_dir.decode_work_dir() as path:
        assert work_dir.remove_abandoned_work_dirs() == 0
        assert os.path.isdir(path)


@pytest.mark.parametrize(("name", "lock"), [(work_dir._PREFIX + "unmarked", False), ("uploads", True)])
def test_a_folder_without_a_lock_or_without_the_prefix_is_kept(root, name, lock):
    kept = _folder(root, name, lock=lock)
    assert work_dir.remove_abandoned_work_dirs() == 0
    assert (kept / "audio.wav").exists()


def test_compose_mounts_the_work_directory_where_the_variable_points():
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text(encoding="utf-8")
    path = "${AUTOBOT_MEDIA_WORK_DIR:-/app/media-work}"
    for volume in ("backend_media_work", "worker_media_work"):
        assert f"- {volume}:{path}\n" in compose
    assert compose.count(f"- AUTOBOT_MEDIA_WORK_DIR={path}\n") == 2
