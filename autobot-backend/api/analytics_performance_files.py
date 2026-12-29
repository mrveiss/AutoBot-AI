# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which files a performance analysis of one path reads, split from ``analytics_performance.py`` (#12358)."""

import asyncio
from pathlib import Path

from utils.file_categorization import is_skipped_path


async def get_files_to_analyze(target_path: Path) -> list[Path]:
    """Get list of Python files to analyze (Issue #398: extracted).

    A directory is read without the parts no scan reads (``SKIP_DIRS``), the managed source checkouts among them.

    Args:
        target_path: Target file or directory path

    Returns:
        List of Python file paths to analyze
    """
    is_file = await asyncio.to_thread(target_path.is_file)
    if is_file:
        return [target_path]

    is_dir = await asyncio.to_thread(target_path.is_dir)
    if is_dir:
        found = await asyncio.to_thread(lambda: list(target_path.rglob("*.py")))
        return [f for f in found if not is_skipped_path(f, target_path)][:100]  # Limit files

    return []  # Path not found
