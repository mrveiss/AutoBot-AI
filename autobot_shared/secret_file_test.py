# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``read_secret_file`` and ``write_private_file``: every failure names the variable, never the value (#19368)."""

import os

import pytest

from autobot_shared.secret_file import SecretFileError, read_secret_file, write_private_file

_VALUE = "s3cr3t-value-for-test"  # pragma: allowlist secret


def _assert_no_value(exc: pytest.ExceptionInfo) -> None:
    assert _VALUE not in str(exc.value)
    assert "SOME_SECRET_FILE" in str(exc.value)


def test_strips_surrounding_whitespace(tmp_path):
    f = tmp_path / "s"
    f.write_text(f"  {_VALUE}\n\n", encoding="utf-8")
    assert read_secret_file("SOME_SECRET_FILE", str(f)) == _VALUE


def test_missing_file_raises_without_value(tmp_path):
    with pytest.raises(SecretFileError) as exc:
        read_secret_file("SOME_SECRET_FILE", str(tmp_path / "absent"))
    _assert_no_value(exc)
    assert "unreadable" in str(exc.value)


def test_empty_file_raises(tmp_path):
    f = tmp_path / "s"
    f.write_text("", encoding="utf-8")
    with pytest.raises(SecretFileError) as exc:
        read_secret_file("SOME_SECRET_FILE", str(f))
    _assert_no_value(exc)
    assert "empty" in str(exc.value)


def test_whitespace_only_file_raises(tmp_path):
    f = tmp_path / "s"
    f.write_text(" \n\t\n", encoding="utf-8")
    with pytest.raises(SecretFileError, match="is empty"):
        read_secret_file("SOME_SECRET_FILE", str(f))


def test_non_utf8_file_raises_without_contents(tmp_path):
    f = tmp_path / "s"
    f.write_bytes(_VALUE.encode() + b"\xff\xfe")
    with pytest.raises(SecretFileError) as exc:
        read_secret_file("SOME_SECRET_FILE", str(f))
    _assert_no_value(exc)
    assert "UTF-8" in str(exc.value)


def test_a_directory_raises_with_a_reason(tmp_path):
    with pytest.raises(SecretFileError, match="unreadable: ."):
        read_secret_file("SOME_SECRET_FILE", str(tmp_path))


def test_write_private_file_is_0600_and_leaves_no_temp(tmp_path):
    target = tmp_path / "keys"
    write_private_file(target, "a=1\n")
    assert target.read_text(encoding="utf-8") == "a=1\n"
    assert target.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["keys"]


def test_write_private_file_replaces_a_symlink_instead_of_following_it(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("untouched", encoding="utf-8")
    link = tmp_path / "keys"
    os.symlink(victim, link)
    write_private_file(link, "a=1\n")
    assert victim.read_text(encoding="utf-8") == "untouched"
    assert not link.is_symlink()
    assert link.read_text(encoding="utf-8") == "a=1\n"
