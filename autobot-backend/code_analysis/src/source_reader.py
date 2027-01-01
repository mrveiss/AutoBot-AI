# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one read of source files for the code analyzers, off the event loop (#24526)."""

import asyncio
from pathlib import Path
from typing import AsyncIterator, Iterable, List, Tuple

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: Files read per thread hop, which also bounds the file texts held at once.
READ_BATCH = 50


def _read_batch(paths: List[Path]) -> List[Tuple[Path, str]]:
    """``(path, text)`` for each readable UTF-8 file; the others are logged and left out."""
    sources = []
    for path in paths:
        try:
            sources.append((path, Path(path).read_text(encoding="utf-8")))
        except (OSError, UnicodeError) as e:
            logger.warning("Could not read %s: %s", path, e)
    return sources


async def iter_sources(paths: Iterable[Path]) -> AsyncIterator[Tuple[Path, str]]:
    """Yield ``(path, text)`` in the order given, one thread call per ``READ_BATCH`` files."""
    pending = list(paths)
    for start in range(0, len(pending), READ_BATCH):
        for source in await asyncio.to_thread(_read_batch, pending[start : start + READ_BATCH]):
            yield source
