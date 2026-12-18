# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23171: release tag choice, strict notes decoding, worktree-root and commit binding."""

import asyncio
import threading
import types

import pytest

from autobot_shared import release_info
from autobot_shared.release_info import get_release_info, get_release_notes, read_release

SHA = "1a" * 20  # a 40-hex commit built from a low-entropy unit, not secret-shaped
OTHER = "2b" * 20


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.setattr(release_info, "RELEASE_INFO_CACHE_TTL_SECONDS", 60)
    monkeypatch.setattr(release_info, "time", types.SimpleNamespace(monotonic=lambda: 1000.0))
    release_info._CACHE.clear()
    release_info._NOTES_CACHE.clear()
    yield
    release_info._CACHE.clear()
    release_info._NOTES_CACHE.clear()


class _Shown:
    def __init__(self, stdout=b"", returncode=0):
        self.stdout, self.returncode = stdout, returncode


def _git(monkeypatch, answers):
    calls = []

    def fake(_root, *argv):
        calls.append(argv)
        return answers.get(argv[0] + (" " + argv[1] if argv[0] == "rev-parse" else ""))

    monkeypatch.setattr(release_info, "_git_output", fake)
    monkeypatch.setattr(release_info, "_configured_version", lambda: None)
    return calls


def test_undecodable_deployed_commit_marker_is_an_unknown_commit(tmp_path, monkeypatch):
    _git(monkeypatch, {})
    (tmp_path / ".deployed_commit").write_bytes(b"\xff\xfe" + SHA.encode())
    assert get_release_info(tmp_path).commit is None
    release_info._CACHE.clear()
    (tmp_path / ".deployed_commit").write_text(SHA + "\n", encoding="utf-8")
    assert get_release_info(tmp_path).commit == SHA


def test_the_highest_release_tag_wins_over_non_release_tags_on_one_sha(tmp_path, monkeypatch):
    tags = "nightly\nv1.2.3\nv1.2.10-rc.1\nv1.2.10\nlatest"
    _git(monkeypatch, {"rev-parse HEAD": SHA, "tag": tags})
    info = get_release_info(tmp_path)
    assert (info.version, info.from_tag) == ("1.2.10", True)


def test_only_non_release_tags_leave_the_commit_unreleased(tmp_path, monkeypatch):
    _git(monkeypatch, {"rev-parse HEAD": SHA, "tag": "nightly"})
    assert get_release_info(tmp_path).version is None


def test_ref_notes_with_malformed_bytes_are_skipped_for_the_next_ref(tmp_path, monkeypatch):
    def fake(argv, **_k):
        return _Shown(b"notes\xff") if argv[1].startswith("origin/release:") else _Shown(b"good notes")

    monkeypatch.setattr(release_info, "run_git", fake)
    assert get_release_notes("0.5.0", tmp_path, tagged=True) == "good notes"


def test_ref_notes_that_are_all_malformed_give_none(tmp_path, monkeypatch):
    monkeypatch.setattr(release_info, "run_git", lambda *_a, **_k: _Shown(b"notes \xc3"))
    assert get_release_notes("0.5.0", tmp_path, tagged=True) is None


def test_a_ref_cut_through_a_character_keeps_the_complete_prefix(tmp_path, monkeypatch):
    monkeypatch.setattr(release_info, "RELEASE_NOTES_MAX_BYTES", 10)
    data = ("a" * 9 + "é" + "b" * 5).encode("utf-8")
    monkeypatch.setattr(release_info, "run_git", lambda *_a, **_k: _Shown(data))
    assert get_release_notes("0.5.0", tmp_path, tagged=True) == "a" * 9


def test_a_subdirectory_of_a_tagged_checkout_reports_no_release(tmp_path, monkeypatch):
    sub = tmp_path / "autobot_shared"
    sub.mkdir()
    _git(monkeypatch, {"rev-parse --show-toplevel": str(tmp_path), "rev-parse HEAD": SHA, "tag": "v1.0.0"})
    assert get_release_info(sub, own_root=True).version is None
    assert get_release_info(sub).version == "1.0.0"
    _git(monkeypatch, {"rev-parse --show-toplevel": str(sub), "rev-parse HEAD": SHA, "tag": "v1.0.0"})
    release_info._CACHE.clear()
    assert get_release_info(sub, own_root=True).version == "1.0.0"


def test_the_release_is_resolved_at_the_given_sha(tmp_path, monkeypatch):
    calls = _git(monkeypatch, {"rev-parse HEAD": SHA, "tag": "v0.2.0"})
    (tmp_path / "changelog").mkdir()
    (tmp_path / "changelog" / "v0.2.0.md").write_text("working tree notes", encoding="utf-8")
    shown = []

    def fake(argv, **_k):
        shown.append(argv)
        return _Shown(b"notes at the sha")

    monkeypatch.setattr(release_info, "run_git", fake)
    info, notes = asyncio.run(read_release(tmp_path, commit=OTHER))
    assert info.commit == OTHER and info.version == "0.2.0"
    assert ("rev-parse", "HEAD") not in calls and ("tag", "--points-at", OTHER) in calls
    assert shown[0] == ["show", f"{OTHER}:changelog/v0.2.0.md"]
    assert notes == "notes at the sha"


def test_a_release_candidate_outranks_a_beta_on_one_commit():
    assert max(["1.2.0-beta.2", "1.2.0-rc.1", "1.2.0-alpha.9"], key=release_info._version_order) == "1.2.0-rc.1"
    assert max(["1.2.0-rc.1", "1.2.0"], key=release_info._version_order) == "1.2.0"


@pytest.mark.parametrize("commit", ["HEAD", "ABCDEF0123456789" * 2 + "ABCDEF01", "12ab", "--all"])
def test_a_commit_that_is_not_a_sha_binds_no_release(tmp_path, commit):
    assert get_release_info(tmp_path, commit=commit) == release_info.ReleaseInfo(version=None, commit=None)


def test_expired_cache_entries_are_dropped_on_write(tmp_path, monkeypatch):
    release_info._CACHE[("old", "", False)] = (999.0, release_info.ReleaseInfo(version=None, commit=None))
    unreleased = release_info.ReleaseInfo(version=None, commit=None)
    monkeypatch.setattr(release_info, "_lookup_release", lambda *args: unreleased)
    get_release_info(tmp_path)
    assert ("old", "", False) not in release_info._CACHE


def test_a_cache_write_waits_for_the_lock_so_threads_never_prune_the_same_key_twice() -> None:
    """Two worker threads pruning at once raised KeyError (#23171 review): the prune-and-insert holds one lock."""
    cache: dict = {}
    with release_info._CACHE_LOCK:
        writer = threading.Thread(target=release_info._store, args=(cache, ("k",), "v", 0.0))
        writer.start()
        writer.join(timeout=0.2)
        assert writer.is_alive() and cache == {}
    writer.join(timeout=5)
    assert not writer.is_alive() and cache[("k",)][1] == "v"
