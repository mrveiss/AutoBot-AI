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

import asyncio
import shutil
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.chat_memory_cleanup import CHAT_KEPT, kept_facts_notice
from api.conversation_delete_audit import audited_conversation_delete
from api.data_storage_categories import (
    LEGACY_TRANSCRIPTS_CATEGORY,
    category_dir,
    get_cleanable_categories,
    get_protected_categories,
    holds_attachments,
    is_cleanable_dir,
    is_protected_dir,
)
from api.data_storage_cleanup_audit import Removal, audited_cleanup
from api.schemas_chat_memory import DataStorageDeleteConversationResponse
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
    DataStorageOldBackupsResponse,
)
from auth_middleware import check_admin_permission
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import project_root
from autobot_shared.security.path_http import require_contained_relative_path
from autobot_shared.security.path_validator import enters_code_sources
from autobot_shared.store_authority import legacy_conversation_transcripts_dir
from chat_history.file_io import is_session_lock_file
from chat_history.legacy_transcripts import legacy_transcript_file
from chat_history.session_lease import SessionLeaseError
from utils.catalog_http_exceptions import raise_server_error
from utils.chat_utils import get_chat_history_manager

router = APIRouter(prefix="/data-storage", tags=["Data Storage"])
logger = get_logger(__name__)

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
    size = float(size_bytes)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs(size) < 1024.0:
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} PB"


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

    # Add cleanable categories; one the clean-up refuses (it holds the configured chat folder) is not offered
    for cat_def in get_cleanable_categories():
        refused = is_protected_dir(DATA_DIR, category_dir(DATA_DIR, cat_def["path"]))
        result.append(_build_storage_category(cat_def, can_cleanup=not refused))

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
async def get_storage_stats(_: None = Depends(check_admin_permission)):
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
async def get_database_files_endpoint(_: None = Depends(check_admin_permission)):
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


def _category_entries(dir_path: Path, limit: int) -> list[dict]:
    """The newest *limit* entries of *dir_path*; the source checkouts are never named (#12358)."""
    listed = []
    for item in dir_path.iterdir():
        try:
            if not enters_code_sources(item, DATA_DIR):
                listed.append((item.stat(), item))
        except OSError:  # a link to nothing, or an entry removed meanwhile, has nothing to report
            pass
    return [
        {
            "name": item.name,
            "is_dir": item.is_dir(),
            "size_bytes": stat.st_size if item.is_file() else 0,
            "size_human": (format_size(stat.st_size) if item.is_file() else "-"),
            "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
        }
        for stat, item in sorted(listed, key=lambda pair: pair[0].st_mtime, reverse=True)[:limit]
    ]


@router.get("/category/{category_path}", response_model=DataStorageCategoryDetailResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_category_details",
    error_code_prefix="DATA_STORAGE",
)
async def get_category_details(
    category_path: str,
    limit: int = Query(default=100, le=1000),
    _: None = Depends(check_admin_permission),
):
    """Get detailed information about a specific storage category."""
    try:
        dir_path = _safe_data_path(category_path)

        if enters_code_sources(dir_path, DATA_DIR) or not dir_path.exists():
            raise HTTPException(status_code=404, detail=f"Category not found: {category_path}")

        if not dir_path.is_dir():
            raise HTTPException(status_code=400, detail=f"Not a directory: {category_path}")

        files = _category_entries(dir_path, limit)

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


def _scan_and_remove_files(dir_path: Path, cutoff_time: float | None, dry_run: bool, done: Removal) -> None:
    """Remove the files of *dir_path* that are older than *cutoff_time*, or only count them. Ref: #1088."""
    for item in dir_path.rglob("*"):
        if item.is_file() and not is_session_lock_file(item):
            try:
                stat = item.stat()
                if cutoff_time and stat.st_mtime > cutoff_time:
                    continue
                if not dry_run:
                    item.unlink()
                done.files_removed += 1
                done.bytes_freed += stat.st_size
            except (OSError, PermissionError):
                done.errors.append(f"Error removing {item.name}")


def _cleanable_dir(category: str) -> Path:
    """The folder of *category*; 404 when there is none, 403 when it holds what a bulk cleanup may not remove."""
    dir_path = _safe_data_path(category)
    if not dir_path.exists():
        raise HTTPException(status_code=404, detail=f"Category not found: {category}")
    if is_protected_dir(DATA_DIR, dir_path):
        detail = f"Category '{category}' is protected and cannot be cleaned up"
        if holds_attachments(DATA_DIR, dir_path):
            detail += ": it holds files attached to chats. The content of a deleted attachment is removed only after "
            detail += "an approval in the review queue, requested when its retention time has passed"
        raise HTTPException(status_code=403, detail=detail)
    if not is_cleanable_dir(DATA_DIR, dir_path):
        raise HTTPException(status_code=403, detail=f"Category '{category}' is not one that can be cleaned up")
    return dir_path


async def _clean_category(request: Request, body: StorageCleanupRequest) -> Removal:
    dir_path = _cleanable_dir(body.category)
    cutoff_time = None
    if body.older_than_days > 0:
        cutoff_time = datetime.now(tz=timezone.utc).timestamp() - (body.older_than_days * 24 * 60 * 60)
    remove = partial(_scan_and_remove_files, dir_path, cutoff_time, body.dry_run)
    if not body.dry_run:
        return await audited_cleanup(request, body.category, {"older_than_days": body.older_than_days}, remove)
    counted = Removal()
    await asyncio.to_thread(remove, counted)
    return counted


@router.post("/cleanup", response_model=CleanupResult)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cleanup_category",
    error_code_prefix="DATA_STORAGE",
)
async def cleanup_category(
    body: StorageCleanupRequest,
    request: Request,
    _: None = Depends(check_admin_permission),
):
    """Clean up files in a storage category. Requires admin permission.

    A cleanup that is not a dry run is on the audit trail; it is refused with 503 when the trail cannot record it.
    Chats and the files attached to them are never removed in bulk (403): a chat is deleted one at a time, and an
    attachment only after an approval in the review queue.
    """
    try:
        done = await _clean_category(request, body)
        logger.info(
            "Cleanup %s: removed %d files, freed %s (dry_run=%s)",
            body.category,
            done.files_removed,
            format_size(done.bytes_freed),
            body.dry_run,
        )
        return CleanupResult(
            category=body.category,
            files_removed=done.files_removed,
            bytes_freed=done.bytes_freed,
            bytes_freed_human=format_size(done.bytes_freed),
            dry_run=body.dry_run,
            errors=done.errors,
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error during cleanup")
        raise_server_error("STORAGE_0004", "Error during cleanup")


def _old_backup_dirs() -> list[Path]:
    return [
        item
        for item in DATA_DIR.iterdir()
        if item.is_dir() and item.name.endswith((".old", ".backup")) and not is_protected_dir(DATA_DIR, item)
    ]


def _old_backup_sizes() -> dict[Path, tuple[int, int]]:
    """``(bytes, files)`` of each old backup folder; reads every file's size, so run it in a thread."""
    return {directory: get_dir_size(directory) for directory in _old_backup_dirs()}


def _remove_backup_dirs(sizes: dict[Path, tuple[int, int]], done: Removal) -> None:
    """Remove the folders of *sizes*, each with its ``(bytes, files)``."""
    for directory, (size, files) in sizes.items():
        try:
            shutil.rmtree(directory)
        finally:  # one that stopped halfway has removed something too; what cannot be listed counts as removed
            size_left, files_left = get_dir_size(directory)
            done.bytes_freed += size - size_left
            done.files_removed += files - files_left
        done.directories_removed.append(directory.name)
        logger.info("Removed backup directory: %s", directory.name)


@router.post("/cleanup/old-backups", response_model=DataStorageOldBackupsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cleanup_old_backups",
    error_code_prefix="DATA_STORAGE",
)
async def cleanup_old_backups(
    request: Request,
    dry_run: bool = Query(default=True),
    _: None = Depends(check_admin_permission),
):
    """Clean up old backup directories (.old, .backup suffixes); on the audit trail unless it is a dry run."""
    try:
        sizes = await asyncio.to_thread(_old_backup_sizes)
        done = Removal()
        if not dry_run:
            names = {"directories": [directory.name for directory in sizes]}
            done = await audited_cleanup(request, "old_backups", names, partial(_remove_backup_dirs, sizes))
        bytes_freed = sum(size for size, _files in sizes.values())
        return {
            "directories_found": [
                {"name": directory.name, "size_bytes": size, "size_human": format_size(size)}
                for directory, (size, _files) in sizes.items()
            ],
            "total_count": len(sizes),
            "bytes_freed": bytes_freed,
            "bytes_freed_human": format_size(bytes_freed),
            "dry_run": dry_run,
            "message": ". ".join(
                [f"{'Would remove' if dry_run else 'Removed'} {len(sizes)} directories", *done.errors]
            ),
        }
    except HTTPException:
        raise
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
    """Delete a conversation and its files; refused with 503 when the audit trail cannot record it (#21988)."""
    try:
        if "/" in conversation_id or "\\" in conversation_id or ".." in conversation_id:
            raise HTTPException(status_code=400, detail="Invalid conversation ID")

        # #18293: a legacy transcript is protected exactly like its bulk category -- its
        # disposal goes through the #17038 review queue, never through this route.
        if legacy_transcript_file(conversation_id) is not None:
            raise HTTPException(
                status_code=403,
                detail=f"Conversation '{conversation_id}' has a protected legacy transcript; "
                "its removal goes through the approval queue",
            )

        files_deleted, errors, memory_cleanup, attachments = await audited_conversation_delete(
            request, get_chat_history_manager(request), conversation_id
        )
        if not files_deleted and not errors and not attachments:
            raise HTTPException(status_code=404, detail=f"Conversation not found: {conversation_id}")
        # The notice says the chat was deleted, so it is not given for a chat that is still there.
        notice = None if CHAT_KEPT in errors else kept_facts_notice(memory_cleanup)
        if notice and memory_cleanup["graph_facts_error"]:  # facts may remain by failure: not a success
            errors.append(notice)
            notice = None

        return {
            "conversation_id": conversation_id,
            "files_deleted": files_deleted,
            "errors": errors,
            "success": len(errors) == 0,
            "memory_cleanup": memory_cleanup,
            "notice": notice,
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
async def get_conversations_summary(_: None = Depends(check_admin_permission)):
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
