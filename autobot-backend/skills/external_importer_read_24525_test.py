# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The skill files of a cloned repository are walked and read in one thread call (#24525)."""

from skills import external_importer


def test_the_skill_tree_reader_returns_each_skill_with_its_code(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "SKILL.md").write_text("doc", encoding="utf-8")
    (tmp_path / "a" / "skill.py").write_text("code", encoding="utf-8")
    (tmp_path / "SKILL.md").write_text("top", encoding="utf-8")

    found = sorted(external_importer._read_skill_tree(str(tmp_path)))

    assert [(text, code) for _, text, code in found] == [("top", None), ("doc", "code")]
