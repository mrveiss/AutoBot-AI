# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What counts as a parsed man page, and where its title comes from."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from services.fast_document_scanner import FastDocumentScanner
from services.man_page_parser import ManPageParser

_RENDERED = "NAME\n       printf - format and print data\n\nSYNOPSIS\n       printf FORMAT\n"


@pytest.fixture
def page(tmp_path):
    """printf(1) as a file on disk, without text."""
    path = tmp_path / "man1" / "printf.1"
    path.parent.mkdir()
    path.write_text("", encoding="utf-8")
    return path


@pytest.fixture
def man(monkeypatch):
    """The ``man`` binary, which answers with a rendered page."""
    answer = MagicMock(return_value=SimpleNamespace(returncode=0, stdout=_RENDERED, stderr=""))
    monkeypatch.setattr(ManPageParser, "_run_man_subprocess", answer)
    return answer


@pytest.mark.parametrize(
    "name_section,title",
    [(".SH NAME\nprintf \\- format data\n", "format data"), (".SH NAME\nprintf\n", "printf"), ("", "")],
    ids=["command-and-description", "command-only", "no-name-section"],
)
def test_the_title_comes_from_the_name_section(page, name_section, title):
    page.write_text(f"{name_section}.SH DESCRIPTION\nPrints its arguments.\n", encoding="utf-8")

    parsed = ManPageParser().parse_man_page(page)

    assert parsed.parse_success
    assert (parsed.title, parsed.description) == (title, "Prints its arguments.")


def test_a_rendered_page_without_a_name_section_is_parsed(man):
    man.return_value.stdout = "DESCRIPTION\n       Prints its arguments.\n"

    parsed = ManPageParser().parse_man_page_with_subprocess("printf", "1")

    assert parsed.parse_success
    assert (parsed.title, parsed.description) == ("", "Prints its arguments.")


def test_a_page_without_text_is_read_and_is_empty(page):
    parsed = ManPageParser().parse_man_page(page)

    assert (parsed.parse_success, parsed.raw_content, parsed.title) == (True, "", "")


@pytest.mark.parametrize("text", [".so man1/echo.1\n", '.SH "NAME"\nprintf\n'], ids=["alias", "quoted-headings"])
def test_a_page_whose_file_has_no_known_section_is_asked_from_man(monkeypatch, page, man, text):
    page.write_text(text, encoding="utf-8")
    # The man directories are the machine's; tmp_path stands in for them.
    monkeypatch.setattr("autobot_shared.security.path_validator.validate_path", lambda path, **_kw: path)

    stored = FastDocumentScanner(MagicMock()).get_man_page_for_storage(str(page), "printf", "1")

    man.assert_called_once_with("printf", "1")
    assert stored["parse_method"] == "subprocess"
    assert "format and print data" in stored["content"]
