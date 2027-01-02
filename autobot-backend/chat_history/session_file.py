# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a chat session has a stored file (#20025)."""

from __future__ import annotations

import os

from autobot_shared.security.path_validator import validate_relative_path
from chat_history.file_io import run_in_chat_io_executor


async def _in_directory(directory: str, session_id: str) -> bool:
    """True when *directory* holds the session's chat file, in the current format or the older one (#23894)."""
    for name in (f"{session_id}_chat.json", f"chat_{session_id}.json"):
        path = str(validate_relative_path(name, directory))
        if await run_in_chat_io_executor(os.path.exists, path):
            return True
    return False


async def session_file_exists(manager, session_id: str) -> bool:
    """True when *session_id* is stored. Raises when that cannot be learned, so a caller can deny."""
    manager._sanitize_session_id(session_id)
    return await _in_directory(manager._get_chats_directory(), session_id)


async def chat_is_stored(manager, session_id: str) -> bool:
    """:func:`session_file_exists` through the manager's public directory, for its writers."""
    return await _in_directory(manager.chats_directory(), session_id)
