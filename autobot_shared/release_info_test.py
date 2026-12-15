# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23171: the release version is the tag at HEAD, never a literal; notes come from changelog/."""

import asyncio
import subprocess
import time
import types

import pytest

from autobot_shared import release_info
from autobot_shared.release_info import (
    UNRELEASED,
    ReleaseInfo,
    get_release_info,
    get_release_notes,
    normalize_version,
    read_release,
)

SHA = "1a" * 20  # a 40-hex commit built from a low-entropy unit, not secret-shaped


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    # An ambient TTL of 0 must not disable the cache these tests assert on; the clock is frozen too.
    monkeypatch.setattr(release_info, "RELEASE_INFO_CACHE_TTL_SECONDS", 60)
    monkeypatch.setattr(release_info, "time", types.SimpleNamespace(monotonic=lambda: 1000.0))
    release_info._CACHE.clear()
    release_info._NOTES_CACHE.clear()
    yield
    release_info._CACHE.clear()
    release_info._NOTES_CACHE.clear()


def _fake_git(monkeypatch, *, tag=None, commit=None, stamped=None):
    def fake(_root, *argv):
        return commit if argv[0] == "rev-parse" else tag

    monkeypatch.setattr(release_info, "_git_output", fake)
    monkeypatch.setattr(release_info, "_configured_version", lambda: stamped)


@pytest.mark.parametrize("raw,want", [("v0.11.0", "0.11.0"), ("0.11.0", "0.11.0"), ("v1.2.3-rc.1", "1.2.3-rc.1")])
def test_release_versions_are_normalised(raw, want):
    assert normalize_version(raw) == want


@pytest.mark.parametrize("raw", [None, "", "v1", "main", "../../etc/passwd", "0.0.1\n/x"])
def test_non_versions_are_rejected(raw):
    assert normalize_version(raw) is None


def test_tag_at_head_is_the_release(tmp_path, monkeypatch):
    _fake_git(monkeypatch, tag="v0.11.0", commit=SHA)
    info = get_release_info(tmp_path)
    assert (info.version, info.commit, info.label) == ("0.11.0", SHA, "0.11.0")


def test_untagged_commit_answers_unreleased_with_its_sha(tmp_path, monkeypatch):
    _fake_git(monkeypatch, tag=None, commit=SHA)
    info = get_release_info(tmp_path)
    assert info == ReleaseInfo(version=None, commit=SHA)
    assert info.label == UNRELEASED


def test_exact_tag_outranks_the_operator_stamp(tmp_path, monkeypatch):
    _fake_git(monkeypatch, tag="v0.11.0", commit=SHA, stamped="0.9.0")
    monkeypatch.setattr(release_info, "project_root", lambda: tmp_path)
    assert get_release_info().version == "0.11.0"


def test_stamp_speaks_only_when_git_cannot_answer_and_only_for_the_default_tree(tmp_path, monkeypatch):
    _fake_git(monkeypatch, tag=None, commit=None, stamped="0.9.0")
    assert get_release_info(tmp_path).version is None
    monkeypatch.setattr(release_info, "project_root", lambda: tmp_path)
    assert get_release_info().version == "0.9.0"


def test_untagged_head_is_unreleased_even_with_a_stamp(tmp_path, monkeypatch):
    _fake_git(monkeypatch, tag=None, commit=SHA, stamped="0.9.0")
    monkeypatch.setattr(release_info, "project_root", lambda: tmp_path)
    assert get_release_info().version is None


def test_tag_is_asked_of_the_sha_that_is_returned(tmp_path, monkeypatch):
    calls = []

    def fake(_root, *argv):
        calls.append(argv)
        return SHA if argv[0] == "rev-parse" else "v0.2.0"

    monkeypatch.setattr(release_info, "_git_output", fake)
    assert get_release_info(tmp_path).commit == SHA
    assert calls[1] == ("tag", "--points-at", SHA)


def test_a_long_malformed_stamp_is_rejected_fast():
    started = time.monotonic()
    assert normalize_version("1.2.3-rc" + "1" * 5000 + "x") is None
    assert time.monotonic() - started < 1.0
    assert normalize_version("1.2.3-rc.1.2") == "1.2.3-rc.1.2"


@pytest.mark.parametrize("exc", [OSError("no git"), subprocess.TimeoutExpired("git", 10)])
def test_a_failing_git_degrades_to_unknown_not_an_error(tmp_path, monkeypatch, exc):
    def boom(*_a, **_k):
        raise exc

    monkeypatch.setattr(release_info, "run_git", boom)
    monkeypatch.setattr(release_info, "_configured_version", lambda: None)
    assert get_release_info(tmp_path) == ReleaseInfo(version=None, commit=None)


def test_git_answers_are_cached_within_the_ttl(tmp_path, monkeypatch):
    _fake_git(monkeypatch, tag=None, commit=SHA)
    first = get_release_info(tmp_path)
    _fake_git(monkeypatch, tag="v9.9.9", commit="a" * 40)
    assert get_release_info(tmp_path) is first
    release_info._CACHE.clear()
    assert get_release_info(tmp_path).version == "9.9.9"


class _Shown:
    def __init__(self, stdout="", returncode=0):
        self.stdout = stdout.encode("utf-8") if isinstance(stdout, str) else stdout
        self.returncode = returncode


def test_absent_file_is_read_from_the_ref_that_has_it(tmp_path, monkeypatch):
    seen = []

    def fake(argv, **_k):
        seen.append(argv)
        return _Shown("## [v0.12.0]\n- ref notes\n") if argv[1].startswith("origin/main:") else _Shown("", 128)

    monkeypatch.setattr(release_info, "run_git", fake)
    assert get_release_notes("0.12.0", tmp_path, tagged=True) == "## [v0.12.0]\n- ref notes"
    assert seen[-1] == ["show", "origin/main:changelog/v0.12.0.md"]


def test_absent_file_and_no_ref_gives_none(tmp_path, monkeypatch):
    monkeypatch.setattr(release_info, "run_git", lambda *_a, **_k: _Shown("", 128))
    assert get_release_notes("0.12.0", tmp_path, tagged=True) is None


def test_ref_notes_are_cached_for_the_ttl_then_looked_up_again(tmp_path, monkeypatch):
    calls = []

    def fake(argv, **_k):
        calls.append(argv)
        return _Shown("notes") if argv[1].startswith("origin/release:") else _Shown("", 128)

    monkeypatch.setattr(release_info, "run_git", fake)
    assert get_release_notes("0.12.0", tmp_path, tagged=True) == "notes"
    seen = len(calls)
    assert get_release_notes("0.12.0", tmp_path, tagged=True) == "notes"
    assert len(calls) == seen
    for key, (_expiry, notes) in list(release_info._NOTES_CACHE.items()):
        release_info._NOTES_CACHE[key] = (0.0, notes)  # expired
    get_release_notes("0.12.0", tmp_path, tagged=True)
    assert len(calls) > seen


def test_a_none_answer_is_cached_too(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(release_info, "run_git", lambda argv, **_k: calls.append(argv) or _Shown("", 128))
    assert get_release_notes("0.13.0", tmp_path, tagged=True) is None
    seen = len(calls)
    assert get_release_notes("0.13.0", tmp_path, tagged=True) is None
    assert len(calls) == seen


def test_fragments_are_never_notes(tmp_path, monkeypatch):
    frag = tmp_path / "changelog" / "unreleased"
    frag.mkdir(parents=True)
    (frag / "1-a.md").write_text("---\ntype: fix\n---\nThe A fix.\n", encoding="utf-8")
    monkeypatch.setattr(release_info, "run_git", lambda *_a, **_k: _Shown("", 128))
    assert get_release_notes("0.12.0", tmp_path, tagged=True) is None


def test_untagged_or_stamped_version_does_no_ref_lookup(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("ref lookup for an unproven version")

    monkeypatch.setattr(release_info, "run_git", boom)
    assert get_release_notes("0.12.0", tmp_path) is None
    assert get_release_notes(None, tmp_path, tagged=True) is None


def test_unreadable_or_undecodable_notes_degrade_to_none(tmp_path, monkeypatch):
    (tmp_path / "changelog").mkdir()
    (tmp_path / "changelog" / "v0.3.0.md").write_bytes(b"\xff\xfe\x00bad")
    monkeypatch.setattr(release_info, "run_git", lambda *_a, **_k: (_ for _ in ()).throw(OSError("no git")))
    assert get_release_notes("0.3.0", tmp_path, tagged=True) is None
    assert get_release_notes("0.4.0", tmp_path) is None


def test_deployed_commit_marker_when_there_is_no_git(tmp_path, monkeypatch):
    _fake_git(monkeypatch, tag=None, commit=None)
    (tmp_path / ".deployed_commit").write_text(SHA + "\n", encoding="utf-8")
    assert get_release_info(tmp_path).commit == SHA


def test_no_git_and_no_marker_means_unknown_commit(tmp_path, monkeypatch):
    _fake_git(monkeypatch, tag=None, commit=None)
    assert get_release_info(tmp_path).commit is None


def test_notes_are_the_versions_changelog_file(tmp_path):
    (tmp_path / "changelog").mkdir()
    (tmp_path / "changelog" / "v0.11.0.md").write_text("## [v0.11.0]\n- fixed\n", encoding="utf-8")
    assert get_release_notes("0.11.0", tmp_path) == "## [v0.11.0]\n- fixed"
    assert get_release_notes("v0.11.0", tmp_path) == "## [v0.11.0]\n- fixed"


def test_no_notes_for_unreleased_missing_or_traversing_versions(tmp_path):
    (tmp_path / "secret.md").write_text("x", encoding="utf-8")
    assert get_release_notes(None, tmp_path) is None
    assert get_release_notes("0.99.0", tmp_path) is None
    assert get_release_notes("../secret", tmp_path) is None


def test_oversized_notes_are_cut(tmp_path, monkeypatch):
    monkeypatch.setattr(release_info, "RELEASE_NOTES_MAX_BYTES", 10)
    (tmp_path / "changelog").mkdir()
    (tmp_path / "changelog" / "v0.1.0.md").write_text("a" * 100, encoding="utf-8")
    assert get_release_notes("0.1.0", tmp_path) == "a" * 10


def test_a_cut_through_a_character_keeps_the_complete_prefix(tmp_path, monkeypatch):
    monkeypatch.setattr(release_info, "RELEASE_NOTES_MAX_BYTES", 10)
    (tmp_path / "changelog").mkdir()
    (tmp_path / "changelog" / "v0.1.0.md").write_text("a" * 9 + "\u00e9" + "b" * 5, encoding="utf-8")
    assert get_release_notes("0.1.0", tmp_path) == "a" * 9


def test_a_whole_file_ending_in_a_partial_character_is_still_rejected(tmp_path):
    (tmp_path / "changelog").mkdir()
    (tmp_path / "changelog" / "v0.1.0.md").write_bytes(b"notes \xc3")
    assert get_release_notes("0.1.0", tmp_path) is None


def test_read_release_returns_info_and_notes(tmp_path, monkeypatch):
    _fake_git(monkeypatch, tag="v0.2.0", commit=SHA)
    (tmp_path / "changelog").mkdir()
    (tmp_path / "changelog" / "v0.2.0.md").write_text("notes", encoding="utf-8")
    info, notes = asyncio.run(read_release(tmp_path))
    assert (info.version, notes) == ("0.2.0", "notes")
