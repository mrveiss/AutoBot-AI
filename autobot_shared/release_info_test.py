# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23171: the release version is the tag at HEAD, never a literal; notes come from changelog/."""

import asyncio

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

SHA = "162f03aeb30d" + "0" * 28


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


def test_stamp_applies_to_the_default_tree_only(tmp_path, monkeypatch):
    _fake_git(monkeypatch, tag=None, commit=SHA, stamped="0.9.0")
    assert get_release_info(tmp_path).version is None
    monkeypatch.setattr(release_info, "project_root", lambda: tmp_path)
    assert get_release_info().version == "0.9.0"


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


def test_read_release_returns_info_and_notes(tmp_path, monkeypatch):
    _fake_git(monkeypatch, tag="v0.2.0", commit=SHA)
    (tmp_path / "changelog").mkdir()
    (tmp_path / "changelog" / "v0.2.0.md").write_text("notes", encoding="utf-8")
    info, notes = asyncio.run(read_release(tmp_path))
    assert (info.version, notes) == ("0.2.0", "notes")
