# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What Codebase Analytics leaves running in the web process, and how server shutdown ends it."""

from .endpoints.duplicates import stop_duplicate_scan
from .source_service import drain_source_cleanups


async def stop_background_work() -> None:
    """Tell the duplicate scan to stop (#14102), then wait for deleted sources' cleanups (#23514).

    The scan runs in the analytics thread pool and the cleanups use the stores, so this runs while both are up.
    """
    try:
        stop_duplicate_scan()
    finally:
        await drain_source_cleanups()
