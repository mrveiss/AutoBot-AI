# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The pattern extractor uses the shared walk and exclusions, judged below each folder (#21004)."""

from pathlib import Path

from services.pattern_extractor import PatternExtractor


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_python_root_below_test_named_folder_is_read_and_build_is_skipped(tmp_path):
    root = tmp_path / "testbed" / "venv-host"
    _write(root / "autobot-backend" / "latest.py", "def kept():\n    return 1\n")
    _write(root / "autobot-backend" / "build" / "made.py", "def built():\n    return 1\n")
    _write(root / "autobot-backend" / "latest_test.py", "def tested():\n    return 1\n")

    patterns = PatternExtractor(base_path=str(root)).extract_from_codebase(languages=["python"])

    assert [p["file_path"] for p in patterns["function"]] == ["autobot-backend/latest.py"]


def test_frontend_root_below_node_modules_is_read_and_nested_dist_is_skipped(tmp_path):
    root = tmp_path / "node_modules" / "host"
    composable = "export function useThing(): { a: string } {}\n"
    _write(root / "autobot-frontend" / "src" / "kept.ts", composable)
    _write(root / "autobot-frontend" / "src" / "dist" / "made.ts", composable)

    patterns = PatternExtractor(base_path=str(root)).extract_from_codebase(languages=["typescript"])

    assert [p["file_path"] for p in patterns["composable"]] == ["autobot-frontend/src/kept.ts"]
