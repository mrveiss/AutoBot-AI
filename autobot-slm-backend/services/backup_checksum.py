# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SHA256 of a stored backup file, read and hashed off the event loop (#24267)."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def _hash_file(path: Path) -> str | None:
    """The file's digest, or None when it is missing or cannot be read."""
    if not path.exists():
        return None

    try:
        sha256 = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(8192):
                sha256.update(chunk)
        return sha256.hexdigest()
    except Exception as e:
        logger.warning("Checksum calculation failed: %s", e)
        return None


async def backup_file_checksum(path: Path) -> str | None:
    """:func:`_hash_file` in a worker thread: a large dump takes seconds to read."""
    return await asyncio.to_thread(_hash_file, path)
