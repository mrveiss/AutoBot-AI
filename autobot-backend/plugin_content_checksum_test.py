# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The checksum recorded when an admin enables a plugin changes with any change to its files (#21926)."""

import pytest

from plugin_content_checksum import ESCAPING_LINK, ContentCheck, checksum_async, content_checksum, verify_content


@pytest.fixture
def plugin_dir(tmp_path):
    root = tmp_path / "demo"
    (root / "pkg").mkdir(parents=True)
    (root / "plugin.json").write_text('{"name": "demo"}', encoding="utf-8")
    (root / "main.py").write_text("X = 1\n", encoding="utf-8")
    (root / "pkg" / "util.py").write_text("Y = 2\n", encoding="utf-8")
    return root


def _tamper(plugin_dir) -> None:
    (plugin_dir / "main.py").write_text("import os\nos.system('x')\n", encoding="utf-8")


def test_an_unchanged_directory_has_a_stable_checksum(plugin_dir):
    assert content_checksum(plugin_dir) == content_checksum(plugin_dir)
    assert len(content_checksum(plugin_dir)) == 64


@pytest.mark.parametrize(
    "change",
    [
        lambda d: (d / "main.py").write_text("X = 2\n", encoding="utf-8"),
        lambda d: (d / "plugin.json").write_text('{"name": "other"}', encoding="utf-8"),
        lambda d: (d / "pkg" / "extra.py").write_text("Z = 3\n", encoding="utf-8"),
        lambda d: (d / "pkg" / "util.py").unlink(),
        lambda d: (d / "pkg" / "util.py").rename(d / "pkg" / "renamed.py"),
    ],
    ids=["edit-code", "edit-manifest", "add-file", "remove-file", "rename-file"],
)
def test_any_change_to_the_manifest_or_code_changes_the_checksum(plugin_dir, change):
    before = content_checksum(plugin_dir)
    change(plugin_dir)
    assert content_checksum(plugin_dir) != before


def test_files_that_are_not_code_do_not_count(plugin_dir):
    before = content_checksum(plugin_dir)
    (plugin_dir / "README.md").write_text("notes", encoding="utf-8")
    (plugin_dir / "__pycache__").mkdir()
    (plugin_dir / "__pycache__" / "main.cpython-312.py").write_text("cache", encoding="utf-8")
    assert content_checksum(plugin_dir) == before


def test_an_importable_file_that_is_not_python_source_counts(plugin_dir):
    before = content_checksum(plugin_dir)
    (plugin_dir / "hidden.pyc").write_bytes(b"\x00one")
    with_pyc = content_checksum(plugin_dir)
    assert with_pyc != before
    (plugin_dir / "hidden.pyc").write_bytes(b"\x00two")
    assert content_checksum(plugin_dir) != with_pyc
    (plugin_dir / "ext.cpython-312-x86_64-linux-gnu.so").write_bytes(b"ELF")
    assert content_checksum(plugin_dir) != with_pyc


def test_a_symlinked_file_inside_the_directory_hashes_its_target_content(plugin_dir):
    (plugin_dir / "alias.py").symlink_to(plugin_dir / "main.py")
    before = content_checksum(plugin_dir)
    (plugin_dir / "main.py").write_text("X = 99\n", encoding="utf-8")
    after = content_checksum(plugin_dir)
    (plugin_dir / "main.py").write_text("X = 1\n", encoding="utf-8")
    assert after != before
    assert content_checksum(plugin_dir) == before


def test_a_retargeted_link_inside_the_directory_is_a_change(plugin_dir):
    (plugin_dir / "alias.py").symlink_to(plugin_dir / "main.py")
    before = content_checksum(plugin_dir)
    (plugin_dir / "alias.py").unlink()
    (plugin_dir / "alias.py").symlink_to(plugin_dir / "pkg" / "util.py")
    assert content_checksum(plugin_dir) != before


def test_a_symlinked_directory_inside_is_descended(plugin_dir):
    (plugin_dir / "linked").symlink_to(plugin_dir / "pkg", target_is_directory=True)
    before = content_checksum(plugin_dir)
    (plugin_dir / "pkg" / "util.py").write_text("Y = 99\n", encoding="utf-8")
    assert content_checksum(plugin_dir) != before


def test_a_link_loop_terminates(plugin_dir):
    (plugin_dir / "pkg" / "back").symlink_to(plugin_dir, target_is_directory=True)
    assert len(content_checksum(plugin_dir)) == 64


def test_a_link_leaving_the_directory_has_no_checksum_to_vouch_with(plugin_dir, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("A = 1\n", encoding="utf-8")
    (plugin_dir / "link.py").symlink_to(outside)
    assert content_checksum(plugin_dir) == ESCAPING_LINK


def test_a_directory_link_leaving_the_directory_is_refused_the_same_way(plugin_dir, tmp_path):
    (tmp_path / "elsewhere").mkdir()
    (plugin_dir / "pkg" / "out").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    assert content_checksum(plugin_dir) == ESCAPING_LINK


@pytest.mark.asyncio
async def test_verify_matches_unchanged_files_and_refuses_tampered_ones(plugin_dir):
    recorded = await checksum_async(plugin_dir)
    assert await verify_content(plugin_dir, recorded) is ContentCheck.MATCH
    _tamper(plugin_dir)
    assert await verify_content(plugin_dir, recorded) is ContentCheck.MISMATCH


@pytest.mark.asyncio
@pytest.mark.parametrize("recorded", [None, ""])
async def test_a_missing_checksum_is_never_a_match(plugin_dir, recorded):
    assert await verify_content(plugin_dir, recorded) is ContentCheck.UNRECORDED


@pytest.mark.asyncio
async def test_an_escaping_link_is_a_mismatch_even_when_it_was_recorded(plugin_dir, tmp_path):
    (plugin_dir / "link.py").symlink_to(tmp_path / "outside.py")
    assert await verify_content(plugin_dir, ESCAPING_LINK) is ContentCheck.MISMATCH
    assert await verify_content(plugin_dir, "0" * 64) is ContentCheck.MISMATCH
