# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Data Storage Management API

Provides endpoints for managing the data folder:
- Storage statistics and usage
- Directory-level cleanup operations
- Conversation/transcript management
- Database file information
"""

import shutil
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.chat_memory_cleanup import (
    kept_chat_errors,
    kept_facts_notice,
    memory_purged_for_delete,
    purge_memory_after_delete,
)
from api.data_storage_categories import (
    LEGACY_TRANSCRIPTS_CATEGORY,
    category_dir,
    get_cleanable_categories,
    get_protected_categories,
)
from api.schemas_system import (
    CleanupResult,
    StorageCategory,
    StorageCleanupRequest,
    StorageStats,
)
from api.schemas_workflows import (
    DataStorageCategoryDetailResponse,
    DataStorageConversationsSummaryResponse,
    DataStorageDatabasesResponse,
    DataStorageDeleteConversationResponse,
    DataStorageOldBackupsResponse,
)
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import project_root
from autobot_shared.security.path_http import require_contained_relative_path
from autobot_shared.security.path_validator import validate_relative_path
from autobot_shared.store_authority import legacy_conversation_transcripts_dir
from chat_history.file_io import is_session_lock_file
from chat_history.legacy_transcripts import legacy_transcript_file
from chat_history.session_lease import SessionLeaseError
from utils.catalog_http_exceptions import raise_server_error
from utils.chat_utils import get_chat_history_manager

router = APIRouter(prefix="/data-storage", tags=["Data Storage"])
logger = get_logger(__name__)

#: What delete_session removes besides the legacy ``chat_<id>.json``: the route reports each one it finds gone.
_SESSION_FILE_SUFFIXES = ("_chat.json", "_terminal_transcript.txt", "_terminal.log")
# Data directory path
DATA_DIR = project_root() / "data"  # #18101: the canonical resolver, not a depth


def _safe_data_path(user_segment: str) -> Path:
    """Resolve a user-supplied path segment under DATA_DIR safely.

    Uses shared path validator (#1721). The legacy transcript category is the one
    that lives outside DATA_DIR (#18293).
    """
    if user_segment == LEGACY_TRANSCRIPTS_CATEGORY:
        return category_dir(DATA_DIR, LEGACY_TRANSCRIPTS_CATEGORY)
    return require_contained_relative_path(user_segment, DATA_DIR)


def format_size(size_bytes: int) -> str:
    """Format bytes to human readable size."""
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs(size_bytes) < 1024.0:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.1f} PB"


def get_dir_size(path: Path) -> tuple[int, int]:
    """Get directory size and file count."""
    total_size = 0
    file_count = 0

    if not path.exists():
        return 0, 0

    try:
        for entry in path.rglob("*"):
            if entry.is_file() and not is_session_lock_file(entry):
                try:
                    total_size += entry.stat().st_size
                    file_count += 1
                except (OSError, PermissionError):
                    pass
    except (OSError, PermissionError):
        pass

    return total_size, file_count


def _build_storage_category(cat_def: dict, can_cleanup: bool) -> StorageCategory:
    """
    Build a StorageCategory from a category definition.

    Issue #665: Extracted from get_storage_categories to reduce function length.

    Args:
        cat_def: Category definition dict with name, path, description
        can_cleanup: Whether this category can be cleaned up

    Returns:
        StorageCategory with computed size and file count
    """
    dir_path = category_dir(DATA_DIR, cat_def["path"])
    size_bytes, file_count = get_dir_size(dir_path)

    return StorageCategory(
        name=cat_def["name"],
        path=cat_def["path"],
        size_bytes=size_bytes,
        size_human=format_size(size_bytes),
        file_count=file_count,
        description=cat_def["description"],
        can_cleanup=can_cleanup,
        cleanup_type="manual" if can_cleanup else "protected",
    )


def get_storage_categories() -> list[StorageCategory]:
    """
    Get all storage categories with their details.

    Issue #665: Refactored to use extracted helpers for category definitions.
    Categories are grouped by type (protected vs cleanable) for maintainability.
    """
    result = []

    # Add protected categories (can_cleanup=False)
    for cat_def in get_protected_categories():
        result.append(_build_storage_category(cat_def, can_cleanup=False))

    # Add cleanable categories (can_cleanup=True)
    for cat_def in get_cleanable_categories():
        result.append(_build_storage_category(cat_def, can_cleanup=True))

    return result


def get_database_files() -> list[dict]:
    """Get information about database files."""
    db_files = []

    for item in DATA_DIR.iterdir():
        if item.is_file() and item.suffix == ".db":
            try:
                stat = item.stat()
                db_files.append(
                    {
                        "name": item.name,
                        "size_bytes": stat.st_size,
                        "size_human": format_size(stat.st_size),
                        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                        "can_cleanup": item.name.startswith("test_"),
                    }
                )
            except (OSError, PermissionError):
                pass

    return sorted(db_files, key=lambda x: x["size_bytes"], reverse=True)


@router.get("/stats", response_model=StorageStats)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_storage_stats",
    error_code_prefix="DATA_STORAGE",
)
async def get_storage_stats():
    """Get comprehensive storage statistics."""
    try:
        categories = get_storage_categories()

        total_size = sum(c.size_bytes for c in categories)
        total_files = sum(c.file_count for c in categories)
        total_dirs = sum(1 for _ in DATA_DIR.iterdir() if _.is_dir())

        for item in DATA_DIR.iterdir():
            if item.is_file():
                try:
                    total_size += item.stat().st_size
                    total_files += 1
                except (OSError, PermissionError):
                    pass

        return StorageStats(
            total_size_bytes=total_size,
            total_size_human=format_size(total_size),
            total_files=total_files,
            total_directories=total_dirs,
            categories=categories,
        )

    except Exception:
        logger.exception("Error getting storage stats")
        raise_server_error("STORAGE_0001", "Error getting storage stats")


@router.get("/databases", response_model=DataStorageDatabasesResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_database_files_endpoint",
    error_code_prefix="DATA_STORAGE",
)
async def get_database_files_endpoint():
    """Get information about database files in the data directory."""
    try:
        db_files = get_database_files()
        total_size = sum(f["size_bytes"] for f in db_files)

        return {
            "databases": db_files,
            "total_count": len(db_files),
            "total_size_bytes": total_size,
            "total_size_human": format_size(total_size),
        }

    except Exception:
        logger.exception("Error getting database files")
        raise_server_error("STORAGE_0002", "Error getting database files")


@router.get("/category/{category_path}", response_model=DataStorageCategoryDetailResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_category_details",
    error_code_prefix="DATA_STORAGE",
)
async def get_category_details(
    category_path: str,
    limit: int = Query(default=100, le=1000),
):
    """Get detailed information about a specific storage category."""
    try:
        dir_path = _safe_data_path(category_path)

        if not dir_path.exists():
            raise HTTPException(status_code=404, detail=f"Category not found: {category_path}")

        if not dir_path.is_dir():
            raise HTTPException(status_code=400, detail=f"Not a directory: {category_path}")

        files = []
        for item in sorted(dir_path.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            try:
                stat = item.stat()
                files.append(
                    {
                        "name": item.name,
                        "is_dir": item.is_dir(),
                        "size_bytes": stat.st_size if item.is_file() else 0,
                        "size_human": (format_size(stat.st_size) if item.is_file() else "-"),
                        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                    }
                )
            except (OSError, PermissionError):
                pass

        total_size, file_count = get_dir_size(dir_path)

        return {
            "category": category_path,
            "total_size_bytes": total_size,
            "total_size_human": format_size(total_size),
            "total_files": file_count,
            "files": files,
            "showing": min(limit, len(files)),
        }

    except HTTPException:
        raise
    except Exception:
        logger.exception("Error getting category details")
        raise_server_error("STORAGE_0003", "Error getting category details")


def _scan_and_remove_files(dir_path: Path, cutoff_time: float | None, dry_run: bool) -> tuple:
    """Helper for cleanup_category. Ref: #1088. Returns (files_removed, bytes_freed, errors)."""
    files_removed = 0
    bytes_freed = 0
    errors = []
    for item in dir_path.rglob("*"):
        if item.is_file() and not is_session_lock_file(item):
            try:
                stat = item.stat()
                if cutoff_time and stat.st_mtime > cutoff_time:
                    continue
                file_size = stat.st_size
                if not dry_run:
                    item.unlink()
                files_removed += 1
                bytes_freed += file_size
            except (OSError, PermissionError):
                errors.append(f"Error removing {item.name}")
    return files_removed, bytes_freed, errors


@router.post("/cleanup", response_model=CleanupResult)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cleanup_category",
    error_code_prefix="DATA_STORAGE",
)
async def cleanup_category(
    request: StorageCleanupRequest,
    _: None = Depends(check_admin_permission),
):
    """Clean up files in a storage category. Requires admin permission."""
    try:
        dir_path = _safe_data_path(request.category)

        if not dir_path.exists():
            raise HTTPException(status_code=404, detail=f"Category not found: {request.category}")

        categories = {c.path: c for c in get_storage_categories()}
        cat_info = categories.get(request.category)

        if cat_info and not cat_info.can_cleanup:
            raise HTTPException(
                status_code=403,
                detail=f"Category '{request.category}' is protected and cannot be cleaned up",
            )

        cutoff_time = None
        if request.older_than_days > 0:
            cutoff_time = datetime.now(tz=timezone.utc).timestamp() - (request.older_than_days * 24 * 60 * 60)

        files_removed, bytes_freed, errors = _scan_and_remove_files(dir_path, cutoff_time, request.dry_run)

        logger.info(
            "Cleanup %s: removed %d files, freed %s (dry_run=%s)",
            request.category,
            files_removed,
            format_size(bytes_freed),
            request.dry_run,
        )

        return CleanupResult(
            category=request.category,
            files_removed=files_removed,
            bytes_freed=bytes_freed,
            bytes_freed_human=format_size(bytes_freed),
            dry_run=request.dry_run,
            errors=errors,
        )

    except HTTPException:
        raise
    except Exception:
        logger.exception("Error during cleanup")
        raise_server_error("STORAGE_0004", "Error during cleanup")


@router.post("/cleanup/old-backups", response_model=DataStorageOldBackupsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cleanup_old_backups",
    error_code_prefix="DATA_STORAGE",
)
async def cleanup_old_backups(
    dry_run: bool = Query(default=True),
    _: None = Depends(check_admin_permission),
):
    """Clean up old backup directories (.old, .backup suffixes)."""
    try:
        directories_found = []
        bytes_freed = 0

        for item in DATA_DIR.iterdir():
            if item.is_dir() and (item.name.endswith(".old") or item.name.endswith(".backup")):
                size, _ = get_dir_size(item)
                directories_found.append(
                    {
                        "name": item.name,
                        "size_bytes": size,
                        "size_human": format_size(size),
                    }
                )
                bytes_freed += size

                if not dry_run:
                    shutil.rmtree(item)
                    logger.info("Removed backup directory: %s", item.name)

        return {
            "directories_found": directories_found,
            "total_count": len(directories_found),
            "bytes_freed": bytes_freed,
            "bytes_freed_human": format_size(bytes_freed),
            "dry_run": dry_run,
            "message": (
                f"Would remove {len(directories_found)} directories"
                if dry_run
                else f"Removed {len(directories_found)} directories"
            ),
        }

    except Exception:
        logger.exception("Error cleaning up old backups")
        raise_server_error("STORAGE_0005", "Error cleaning up old backups")


@router.delete("/conversations/{conversation_id}", response_model=DataStorageDeleteConversationResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="delete_conversation",
    error_code_prefix="DATA_STORAGE",
)
async def delete_conversation(
    conversation_id: str,
    request: Request,
    _: None = Depends(check_admin_permission),
):
    """Delete a specific conversation and its associated files."""
    try:
        if "/" in conversation_id or "\\" in conversation_id or ".." in conversation_id:
            raise HTTPException(status_code=400, detail="Invalid conversation ID")

        files_deleted: list[str] = []
        errors: list[str] = []

        # #18293: a legacy transcript is protected exactly like its bulk category -- its
        # disposal goes through the #17038 review queue, never through this route.
        if legacy_transcript_file(conversation_id) is not None:
            raise HTTPException(
                status_code=403,
                detail=f"Conversation '{conversation_id}' has a protected legacy transcript; "
                "its removal goes through the approval queue",
            )

        # #20862: the session files go through delete_session -- the one delete, which takes the session
        # lease and is fenced like a save -- so a delete cannot race a write and be undone by it.
        manager = get_chat_history_manager(request)
        chats_dir = Path(manager.chats_directory())  # the directory delete_session itself works on
        names = [f"{conversation_id}{suffix}" for suffix in _SESSION_FILE_SUFFIXES] + [f"chat_{conversation_id}.json"]
        present = [n for n in names if validate_relative_path(n, chats_dir).exists()]
        async with memory_purged_for_delete(manager, conversation_id) as memory_before:  # #23894
            try:
                deleted = await manager.delete_session(conversation_id)
                if not deleted and any(validate_relative_path(n, chats_dir).exists() for n in present):
                    errors.append("Error deleting chat file")  # the manager refused and a file is still there
            except SessionLeaseError:
                raise  # answered by the app-wide handler (initialization/session_lease_handlers.py)
            except Exception:
                logger.exception("Unexpected error deleting conversation files")
                errors.append("Error deleting chat file")
            files_deleted.extend(n for n in present if not validate_relative_path(n, chats_dir).exists())
        chat_kept = await kept_chat_errors(manager, conversation_id, memory_before)
        errors.extend(chat_kept)

        if not files_deleted and not errors:
            raise HTTPException(status_code=404, detail=f"Conversation not found: {conversation_id}")

        memory_cleanup = await purge_memory_after_delete(conversation_id, memory_before)
        errors.extend(e for k, e in memory_cleanup.items() if k.endswith("_error") and e)
        if not chat_kept:  # the notice says the chat was deleted
            errors.extend(filter(None, [kept_facts_notice(memory_cleanup)]))  # not a plain success

        return {
            "conversation_id": conversation_id,
            "files_deleted": files_deleted,
            "errors": errors,
            "success": len(errors) == 0,
            "memory_cleanup": memory_cleanup,
        }

    except (HTTPException, SessionLeaseError):
        raise
    except Exception:
        logger.exception("Error deleting conversation")
        raise_server_error("STORAGE_0006", "Error deleting conversation")


@router.get("/conversations/summary", response_model=DataStorageConversationsSummaryResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_conversations_summary",
    error_code_prefix="DATA_STORAGE",
)
async def get_conversations_summary():
    """Get summary of stored conversations."""
    try:
        transcripts_dir = legacy_conversation_transcripts_dir()
        chats_dir = DATA_DIR / "chats"

        transcripts_size, transcripts_count = get_dir_size(transcripts_dir)
        chats_size, chats_count = get_dir_size(chats_dir)

        conversation_ids = set()

        if transcripts_dir.exists():
            for f in transcripts_dir.glob("*.json"):
                conversation_ids.add(f.stem)

        if chats_dir.exists():
            for f in chats_dir.glob("*_chat.json"):
                conversation_ids.add(f.stem.replace("_chat", ""))

        return {
            "unique_conversations": len(conversation_ids),
            "transcripts": {
                "count": transcripts_count,
                "size_bytes": transcripts_size,
                "size_human": format_size(transcripts_size),
            },
            "chats": {
                "count": chats_count,
                "size_bytes": chats_size,
                "size_human": format_size(chats_size),
            },
            "total_size_bytes": transcripts_size + chats_size,
            "total_size_human": format_size(transcripts_size + chats_size),
        }

    except Exception:
        logger.exception("Error getting conversations summary")
        raise_server_error("STORAGE_0007", "Error getting conversations summary")
