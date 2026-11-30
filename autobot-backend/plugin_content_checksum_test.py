# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The checksum recorded when an admin enables a plugin changes with any change to its files (#21926)."""

import pytest

from plugin_content_checksum import ContentCheck, checksum_async, content_checksum, verify_content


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


def test_a_symlink_is_hashed_by_its_target_and_never_followed(plugin_dir, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("A = 1\n", encoding="utf-8")
    (plugin_dir / "link.py").symlink_to(outside)
    before = content_checksum(plugin_dir)
    outside.write_text("A = 2\n", encoding="utf-8")
    assert content_checksum(plugin_dir) == before, "the target's content is not part of the directory"
    (plugin_dir / "link.py").unlink()
    (plugin_dir / "link.py").symlink_to(tmp_path / "elsewhere.py")
    assert content_checksum(plugin_dir) != before, "a retargeted link is a change"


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
