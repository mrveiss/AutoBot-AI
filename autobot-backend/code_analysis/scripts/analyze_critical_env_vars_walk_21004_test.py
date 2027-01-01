# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The critical-values script reads through the shared walk (#21004)."""

import asyncio

import pytest

from code_analysis.scripts.analyze_critical_env_vars import CriticalEnvAnalyzer


@pytest.mark.asyncio
async def test_skipped_directories_and_test_files_are_not_read(tmp_path, monkeypatch):
    for name in ("app/latest.py", "venv/vendored.py", "app/test_app.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread((tmp_path / name).write_text, 'DB = "state.db"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    results = await CriticalEnvAnalyzer().find_critical_hardcoded_values()

    assert [match["file"] for match in results["database_paths"]] == ["app/latest.py"]
