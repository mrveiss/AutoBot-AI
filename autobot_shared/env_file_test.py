# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one ``.env`` reader keeps a quoted value's text and drops a trailing comment (#19232)."""

from pathlib import Path

import pytest

from autobot_shared.env_file import EnvFileUnreadable, parse_env_file, parse_env_text


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('KEY="2" # note', "2"),  # quoted, then a comment: the quotes used to survive
        ("KEY='2' #x", "2"),
        ('KEY="a # b"', "a # b"),  # a # inside quotes is data
        ('KEY="2"', "2"),
        ("KEY=2 # note", "2"),  # unquoted: ` #` opens a comment
        ("KEY=a#b", "a#b"),  # no space: not a comment
        ('KEY="2" trailing', '"2" trailing'),  # text after the quote is not a comment: kept verbatim
        ('KEY="unterminated # c', '"unterminated'),  # no closing quote: the unquoted rule applies
        ("KEY=", ""),
    ],
)
def test_value_forms(line: str, expected: str) -> None:
    assert parse_env_text(line) == {"KEY": expected}


def test_comment_and_blank_lines_are_skipped() -> None:
    assert parse_env_text("# c\n\nA=1\nB='two' # why\n") == {"A": "1", "B": "two"}


def test_a_missing_file_is_empty(tmp_path: Path) -> None:
    assert parse_env_file(tmp_path / "absent.env") == {}


def test_a_directory_is_unreadable_not_empty(tmp_path: Path) -> None:
    with pytest.raises(EnvFileUnreadable) as caught:
        parse_env_file(tmp_path)
    assert caught.value.path == tmp_path and str(tmp_path) in str(caught.value)


def test_a_file_without_read_permission_is_unreadable(tmp_path: Path, monkeypatch) -> None:
    """The refusal is simulated: a chmod would not stop a test run as root."""

    def refuse(self, *args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "read_text", refuse)
    with pytest.raises(EnvFileUnreadable) as caught:
        parse_env_file(tmp_path / ".env")
    assert caught.value.reason == "permission denied"


def test_a_non_utf8_file_is_unreadable_and_its_content_is_not_quoted(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_bytes(b"SECRET=\xff\n")
    with pytest.raises(EnvFileUnreadable) as caught:
        parse_env_file(env)
    assert caught.value.reason == "not UTF-8 (byte 7)"
    assert "SECRET" not in str(caught.value)
    assert caught.value.__context__ is None, "a chained decode error carries the file's bytes"
