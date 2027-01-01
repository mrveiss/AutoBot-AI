# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The skill files of a cloned repository are walked and read off the event loop (#24525)."""

import threading
from unittest.mock import AsyncMock

import pytest

from skills import external_importer


@pytest.fixture()
def skill_md(tmp_path):
    path = tmp_path / "SKILL.md"
    path.write_text("no manifest", encoding="utf-8")
    return path


@pytest.mark.asyncio
async def test_an_import_walks_and_reads_the_skill_tree_off_the_loop(tmp_path, skill_md, monkeypatch):
    seen: list[tuple[str, int]] = []

    def _walk(_root):
        seen.append(("walk", threading.get_ident()))
        return [str(skill_md)]

    def _read_py(_path):
        seen.append(("read", threading.get_ident()))

    monkeypatch.setattr(external_importer, "_validate_git_url", AsyncMock())
    monkeypatch.setattr(external_importer, "_git_available", AsyncMock(return_value=True))
    monkeypatch.setattr(external_importer, "_ensure_cache_dir", lambda: str(tmp_path))
    monkeypatch.setattr(external_importer, "_run_git", AsyncMock())
    monkeypatch.setattr(external_importer, "_walk_skill_mds", _walk)
    monkeypatch.setattr(external_importer, "_read_adjacent_py", _read_py)

    await external_importer.ExternalSkillImporter().import_git_repo("https://host.invalid/repo")

    assert [step for step, _ in seen] == ["walk", "read"]
    assert threading.get_ident() not in [thread for _, thread in seen]
