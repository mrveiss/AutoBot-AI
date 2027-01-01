# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Storage category definitions and their on-disk directories (Issue #665, #18293).

Extracted from ``api/data_storage.py``. Every category lives under the data
directory except the legacy conversation transcripts, which live where their
retired writer put them (``legacy_conversation_transcripts_dir``). That category
is PROTECTED: bulk cleanup cannot remove sessions whose turns exist only there. So
are the chat sessions (#21988), wherever they are configured to be: each delete is recorded, one chat at a time.
So are the files attached to chats (#23984): their bytes wait for an approval (``conversation_file_cleanup``, #20234),
and removing them here would leave their database records pointing at nothing.
"""

from pathlib import Path

from autobot_shared.store_authority import legacy_conversation_transcripts_dir
from chat_history.base import configured_chats_directory
from conversation_file_manager import ConversationFileManager

#: The category id of the legacy transcripts -- the store_authority concept name, not
#: a directory: the directory comes from SSOT config (#18293).
LEGACY_TRANSCRIPTS_CATEGORY = "legacy_conversation_transcripts"
#: The files attached to chats (#23984).
ATTACHMENTS_CATEGORY = "conversation_files"


def category_dir(data_dir: Path, category_path: str) -> Path:
    """The directory holding *category_path*'s files."""
    if category_path == LEGACY_TRANSCRIPTS_CATEGORY:
        return legacy_conversation_transcripts_dir()
    return data_dir / category_path


# =============================================================================
# Storage Category Definitions (Issue #665)
# =============================================================================


def _overlaps(directory: Path, paths: list[Path]) -> bool:
    """Whether *directory* is in, or holds, one of *paths*."""
    target = directory.resolve()
    return any(target.is_relative_to(path) or path.is_relative_to(target) for path in (p.resolve() for p in paths))


def holds_attachments(data_dir: Path, directory: Path) -> bool:
    """Whether cleaning *directory* would reach files attached to chats, or their database, wherever they are."""
    return _overlaps(directory, [data_dir / ATTACHMENTS_CATEGORY, *ConversationFileManager.default_paths()])


def is_protected_dir(data_dir: Path, directory: Path) -> bool:
    """Whether cleaning *directory* would reach a protected category, whatever the request called it."""
    protected = [category_dir(data_dir, category["path"]) for category in get_protected_categories()]
    protected.append(Path(configured_chats_directory()))  # may be any folder, one of the cleanable ones too
    return _overlaps(directory, protected) or holds_attachments(data_dir, directory)


def is_cleanable_dir(data_dir: Path, directory: Path) -> bool:
    """Whether *directory* is, or is in, a category offered for cleanup; any other folder is not (#23984)."""
    offered = [(data_dir / category["path"]).resolve() for category in get_cleanable_categories()]
    return any(directory.resolve().is_relative_to(path) for path in offered)


def get_protected_categories() -> list[dict]:
    """
    Get protected storage categories (cannot be cleaned up).

    Issue #665: Extracted from get_storage_categories to reduce function length.
    These are critical system data stores that should not be modified.
    """
    return [
        {
            "name": "ChromaDB Vectors",
            "path": "chromadb",
            "description": "Vector embeddings database for semantic search",
        },
        {
            "name": "Knowledge Base ChromaDB",
            "path": "chromadb_kb",
            "description": "Knowledge base vector embeddings",
        },
        {
            "name": "Knowledge Files",
            "path": "knowledge",
            "description": "Knowledge base configuration files",
        },
        {
            "name": "Knowledge Base Data",
            "path": "knowledge_base",
            "description": "Knowledge base documents and embeddings",
        },
        {
            "name": "System Knowledge",
            "path": "system_knowledge",
            "description": "System procedures, workflows, and tools",
        },
        {
            "name": "Memory Storage",
            "path": "memory",
            "description": "Agent memory and context storage",
        },
        {
            "name": "MCP Tools",
            "path": "mcp_tools",
            "description": "MCP tool configurations",
        },
        {
            # #21988: a bulk cleanup would skip the audit record and the session lease of each chat.
            "name": "Chat Sessions",
            "path": "chats",
            "description": "Chat sessions and terminal transcripts; deleted one at a time, or by chat retention",
        },
        {
            # #23984: a deleted file's bytes go only with an approved proposal (#17038, #20234).
            "name": "Conversation Files",
            "path": ATTACHMENTS_CATEGORY,
            "description": "Files attached to conversations; a deleted file is removed after an approval",
        },
        {
            # #18293: read-only legacy store; disposal goes through the #17038 review queue.
            "name": "Conversation Transcripts (legacy)",
            "path": LEGACY_TRANSCRIPTS_CATEGORY,
            "description": "Legacy chat transcripts, read-only; chat sessions are the system of record",
        },
    ]


def get_cleanable_categories() -> list[dict]:
    """
    Get cleanable storage categories (can be manually cleaned up).

    Issue #665: Extracted from get_storage_categories to reduce function length.
    These are user data and reports that can be safely removed.
    """
    return [
        {
            "name": "Anti-Pattern Reports",
            "path": "anti_pattern_reports",
            "description": "Code anti-pattern detection reports",
        },
        {
            "name": "Reports",
            "path": "reports",
            "description": "Generated analysis reports",
        },
        {
            "name": "File Manager Root",
            "path": "file_manager_root",
            "description": "File manager sandbox root directory",
        },
        {
            "name": "Security Data",
            "path": "security",
            "description": "Security scan results and configurations",
        },
    ]
