# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The architecture report says which tree it analysed (#17583)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).parent))  # this package is imported by bare name (#15914)

from architectural_pattern_analyzer import ArchitecturalPatternAnalyzer  # noqa: E402


@pytest.mark.asyncio
async def test_the_report_names_the_analysed_tree(tmp_path):
    await asyncio.to_thread((tmp_path / "mod.py").write_text, "class Thing:\n    pass\n", encoding="utf-8")
    redis = AsyncMock()
    redis.scan.return_value = (0, [])

    report = await ArchitecturalPatternAnalyzer(redis).analyze_architecture(str(tmp_path), ["*.py"])

    assert report["analyzed_tree"] == {"kind": "directory", "commit": None}
