#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Tests for scripts/finalize_changelog.py (#22752)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent / "finalize_changelog.py"
_spec = importlib.util.spec_from_file_location("finalize_changelog", _PATH)
fc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fc)  # type: ignore[union-attr]

CLIFF = """# Changelog

## [0.11.0] - 2026-12-09

### Bug Fixes

- *(types)* Regenerate api types (#22726)

- *(types)* Regenerate api types (#22726)

- *(ci)* Other fix (#1)

## [0.10.0] - 2026-09-28

### Bug Fixes

- *(types)* Regenerate api types (#22726)
"""


def test_version_file_date_reads_v_prefixed_heading():
    assert fc.version_file_date("## [v0.11.0] - 2026-12-05\n", "v0.11.0") == "2026-12-05"


def test_version_file_date_missing_heading_raises():
    with pytest.raises(ValueError):
        fc.version_file_date("## [v0.10.0] - 2026-09-28\n", "v0.11.0")


def test_release_section_takes_the_per_version_file_date():
    out = fc.finalize(CLIFF, "v0.11.0", "2026-12-05")
    assert "## [0.11.0] - 2026-12-05" in out
    assert "2026-12-09" not in out


def test_duplicate_bullet_in_a_section_appears_once():
    out = fc.finalize(CLIFF, "v0.11.0", "2026-12-05")
    new, old = out.split("## [0.10.0]")
    assert new.count("Regenerate api types (#22726)") == 1
    assert "\n\n\n" not in out
    assert old.count("Regenerate api types (#22726)") == 1  # older sections untouched


def test_cliffs_own_double_blank_before_a_heading_is_kept():
    text = "## [0.11.0] - 2026-12-09\n\n- a (#1)\n\n- a (#1)\n\n\n### Features\n\n- b (#2)\n"
    out = fc.finalize(text, "v0.11.0", "2026-12-05")
    assert out.count("- a (#1)") == 1
    assert "- a (#1)\n\n\n### Features" in out


def test_missing_release_section_is_an_error():
    with pytest.raises(ValueError, match="--tag"):
        fc.finalize("## [Unreleased]\n\n- x\n", "v0.11.0", "2026-12-05")


def test_entries_left_under_unreleased_is_an_error():
    text = "## [Unreleased]\n\n- late\n\n" + CLIFF
    with pytest.raises(ValueError, match="Unreleased"):
        fc.finalize(text, "v0.11.0", "2026-12-05")


def test_the_changelog_ends_with_one_newline():
    out = fc.finalize(CLIFF + "\n\n\n", "v0.11.0", "2026-12-05")
    assert out.endswith("(#22726)\n")


def test_empty_unreleased_is_allowed():
    fc.finalize("## [Unreleased]\n\n" + CLIFF, "v0.11.0", "2026-12-05")


def test_older_released_sections_take_their_per_version_file_date():
    out = fc.finalize(CLIFF, "v0.11.0", "2026-12-05", {"0.10.0": "2026-09-27"})
    assert "## [0.10.0] - 2026-09-27" in out
    assert "## [0.11.0] - 2026-12-05" in out


def test_sections_without_a_file_keep_the_cliff_date():
    out = fc.finalize(CLIFF, "v0.11.0", "2026-12-05", {})
    assert "## [0.10.0] - 2026-09-28" in out


def test_duplicates_in_a_previously_released_section_are_dropped():
    head = "## [0.10.0] - 2026-09-28\n"
    text = CLIFF.replace(head, head + "\n- *(ci)* Dup (#2)\n\n- *(ci)* Dup (#2)\n")
    out = fc.finalize(text, "v0.11.0", "2026-12-05")
    assert out.count("Dup (#2)") == 1


def test_released_dates_reads_every_per_version_file(tmp_path):
    (tmp_path / "v0.11.0.md").write_text("## [v0.11.0] - 2026-12-05\n", encoding="utf-8")
    (tmp_path / "v0.10.0.md").write_text("## [v0.10.0] - 2026-09-28\n", encoding="utf-8")
    (tmp_path / "v0.9.0.md").write_text("no heading\n", encoding="utf-8")
    assert fc.released_dates(tmp_path) == {"0.11.0": "2026-12-05", "0.10.0": "2026-09-28"}


@pytest.mark.parametrize("tail", ["", "\n\n\n"])
def test_the_index_ends_in_exactly_one_newline(tail):
    """git-cliff left three trailing blank lines in the v0.10.0 index, and every main merge then failed (#19535)."""
    out = fc.finalize(CLIFF + tail, "v0.11.0", "2026-12-05")
    assert out.endswith("\n") and not out.endswith("\n\n")
