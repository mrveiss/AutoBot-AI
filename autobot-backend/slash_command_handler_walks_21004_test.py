# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The documentation search judges "archive" and "legacy" below the docs root (#21004)."""

import asyncio

import pytest

from slash_command_handler import DocsCommand


@pytest.mark.asyncio
async def test_docs_root_below_a_legacy_folder_still_finds_documents(tmp_path):
    docs = tmp_path / "legacy" / "docs"
    (docs / "archive").mkdir(parents=True)
    await asyncio.to_thread((docs / "guide.md").write_text, "# Guide\n", encoding="utf-8")
    await asyncio.to_thread((docs / "archive" / "guide-old.md").write_text, "# Old\n", encoding="utf-8")

    result = await DocsCommand("guide", docs, {})._search_docs("guide")

    assert result.file_paths == ["guide.md"]
