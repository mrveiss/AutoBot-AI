# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the two file managers do, once, for the root they are given (#24526).

``api.files`` and ``api.sandbox_files`` keep their addresses, response models and permission checks; the work
behind them is here. Every path is resolved once, and the resolved path is the one that is used.
"""

from __future__ import annotations

import mimetypes
import os
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiofiles
from fastapi import HTTPException, Request

from api.file_manager_delete_guard import entry_count, require_deletable
from api.schemas_system import FileInfo
from autobot_shared.logging_manager import get_logger
from constants.error_constants import ERR_DIRECTORY_NOT_FOUND, ERR_FILE_NOT_FOUND, ERR_FILE_OR_DIR_NOT_FOUND
from security.upload_filename_policy import ALLOWED_EXTENSIONS
from utils.io_executor import run_in_file_executor
from utils.path_validation import is_invalid_name

if TYPE_CHECKING:
    from security_layer import SecurityLayer

logger = get_logger(__name__)

#: ``detail.code`` of the refusal to delete or rename a root.
ROOT_PROTECTED = "root_protected"


@dataclass(frozen=True)
class FileRoot:
    """One file manager's root for one request."""

    name: str
    path: Path
    content_url: str
    #: Resolves a requested path below ``path`` or refuses it with a 400.
    resolve: Callable[[str, Path], Path]


@dataclass(frozen=True)
class FileActor:
    """Who asks for a change, and the log that keeps it."""

    request: Request
    user: dict
    security_layer: "SecurityLayer"

    @asynccontextmanager
    async def audit_log(self, action: str, **details: Any) -> AsyncIterator[dict[str, Any]]:
        """Write one record for *action* when the block ends: success, denied or failed. The block may add details."""
        outcome = "success"
        try:
            yield details
        except HTTPException as exc:
            outcome = "failed" if exc.status_code == 404 else "denied"
            details["reason"] = exc.detail["code"] if isinstance(exc.detail, dict) else exc.detail
            raise
        except BaseException as exc:
            outcome, details["reason"] = "failed", type(exc).__name__
            raise
        finally:
            client = self.request.client
            details.update(user_role=self.user.get("role", "unknown"), ip=client.host if client else "unknown")
            self.security_layer.audit_log(action, self.user.get("username") or "unknown", outcome, details)


def get_file_info(file_path: Path, relative_path: str) -> FileInfo:
    """Get file information for a given path"""
    stat = file_path.stat()
    is_file = file_path.is_file()
    return FileInfo(
        name=file_path.name,
        path=relative_path,
        is_directory=file_path.is_dir(),
        size=stat.st_size if is_file else None,
        mime_type=mimetypes.guess_type(str(file_path))[0] if is_file else None,
        last_modified=datetime.fromtimestamp(stat.st_mtime),
        permissions=oct(stat.st_mode)[-3:],
        extension=file_path.suffix.lower() if file_path.suffix else None,
    )


async def _item_info(root: FileRoot, item: Path) -> FileInfo:
    return await run_in_file_executor(get_file_info, item, str(item.relative_to(root.path)))


# Reading ======================================================================


async def _existing_file(root: FileRoot, path: str) -> Path:
    target = root.resolve(path, root.path)
    if not await run_in_file_executor(target.exists):
        raise HTTPException(status_code=404, detail=ERR_FILE_NOT_FOUND)
    if not await run_in_file_executor(target.is_file):
        raise HTTPException(status_code=400, detail="Path is not a file")
    return target


async def _read_text(target: Path) -> str | None:
    """The file's text; ``None`` when it is not UTF-8."""
    try:
        async with aiofiles.open(target, "r", encoding="utf-8") as f:
            return await f.read()
    except OSError as e:
        logger.error("Failed to read file %s: %s", target, e)
        raise HTTPException(status_code=500, detail="Internal server error")
    except UnicodeDecodeError as e:
        logger.debug("File is binary, skipping content read: %s", e)
        return None


def _file_type(mime_type: str | None) -> str:
    """The preview type: text, image, pdf or binary."""
    if not mime_type:
        return "binary"
    if mime_type.startswith("text/"):
        return "text"
    if mime_type.startswith("image/"):
        return "image"
    return "pdf" if mime_type == "application/pdf" else "binary"


async def view_file(root: FileRoot, path: str) -> dict[str, Any]:
    """A file's information, with its content when it is text."""
    target = await _existing_file(root, path)
    file_info = await _item_info(root, target)
    content = await _read_text(target) if _file_type(file_info.mime_type) == "text" else None
    return {"file_info": file_info, "content": content, "is_text": content is not None}


async def preview_file(root: FileRoot, path: str) -> dict[str, Any]:
    """A file's preview type, its content when it is text, and the address of its content."""
    target = await _existing_file(root, path)
    file_info = await _item_info(root, target)
    file_type, content = _file_type(file_info.mime_type), None
    if file_type == "text":
        content = await _read_text(target)
        file_type = "binary" if content is None else "text"
    return {
        "type": file_type,
        "url": f"{root.content_url}/{path}",
        "content": content,
        "mime_type": file_info.mime_type,
        "size": file_info.size or 0,
        "name": file_info.name,
    }


def build_directory_tree(directory: Path, root: Path) -> list:
    """Recursively build the file-browser tree under *directory*, paths relative to *root*.

    Sync (run it in the file executor). The one tree walk shared by ``/files/tree``
    and ``/sandbox/files/tree`` (#18731).
    """
    try:
        items = []
        for item in sorted(directory.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            try:
                item_info: dict[str, Any] = {
                    "name": item.name,
                    "path": str(item.relative_to(root)),
                    "type": "directory" if item.is_dir() else "file",
                }
                if item.is_file():
                    item_info["size"] = item.stat().st_size
                    item_info["extension"] = item.suffix.lower() if item.suffix else None
                else:
                    item_info["children"] = build_directory_tree(item, root)
                items.append(item_info)
            except (OSError, PermissionError) as e:
                logger.warning("Skipping inaccessible item %s: %s", item, e)
        return items
    except Exception as e:
        logger.error("Error building tree for %s: %s", directory, e)
        return []


def collect_directory_stats(root: Path) -> tuple:
    """``(total_files, total_directories, total_size)`` under *root*; shared by both file managers (#18731)."""
    total_files = total_directories = total_size = 0
    for item in root.rglob("*"):
        if item.is_file():
            total_files += 1
            total_size += item.stat().st_size
        elif item.is_dir():
            total_directories += 1
    return total_files, total_directories, total_size


async def directory_tree(root: FileRoot, path: str) -> dict[str, Any]:
    """The tree below a folder."""
    target = root.resolve(path, root.path)
    if not await run_in_file_executor(target.exists):
        raise HTTPException(status_code=404, detail=ERR_DIRECTORY_NOT_FOUND)
    if not await run_in_file_executor(target.is_dir):
        raise HTTPException(status_code=400, detail="Path is not a directory")
    return {"path": path, "tree": await run_in_file_executor(build_directory_tree, target, root.path)}


async def directory_stats(root: FileRoot, max_file_size: int) -> dict[str, Any]:
    """Totals below the root, and the limits of an upload."""
    total_files, total_directories, total_size = await run_in_file_executor(collect_directory_stats, root.path)
    return {
        "sandbox_root": str(root.path),
        "total_files": total_files,
        "total_directories": total_directories,
        "total_size": total_size,
        "total_size_mb": round(total_size / (1024 * 1024), 2),
        "max_file_size_mb": max_file_size // (1024 * 1024),
        "allowed_extensions": sorted(ALLOWED_EXTENSIONS),
    }


# Changing =====================================================================


def _require_one_part(name: str, refusal: str) -> None:
    """Refuse a new name that is not exactly one part of a path."""
    if is_invalid_name(name):
        raise HTTPException(status_code=400, detail=refusal)


async def _existing_item(root: FileRoot, path: str) -> Path:
    """The file or folder at *path*; the root itself is refused."""
    target = root.resolve(path, root.path)
    if target == root.path:
        message = "The root folder cannot be deleted or renamed"
        raise HTTPException(status_code=400, detail={"code": ROOT_PROTECTED, "message": message})
    if not await run_in_file_executor(target.exists):
        raise HTTPException(status_code=404, detail=ERR_FILE_OR_DIR_NOT_FOUND)
    return target


async def rename_item(root: FileRoot, actor: FileActor, path: str, new_name: str) -> dict[str, Any]:
    """Give a file or folder another name in the same folder."""
    async with actor.audit_log("file_rename", root=root.name, old_path=path, new_name=new_name) as details:
        _require_one_part(new_name, "Invalid file/directory name")
        source = await _existing_item(root, path)
        target = source.parent / new_name
        if await run_in_file_executor(os.path.lexists, target):
            raise HTTPException(status_code=409, detail=f"A file or directory named '{new_name}' already exists")
        await run_in_file_executor(source.rename, target)
        item_info = await _item_info(root, target)
        details.update(new_path=item_info.path, type="directory" if item_info.is_directory else "file")
        return {"message": f"Successfully renamed to '{new_name}'", "item_info": item_info}


async def create_folder(root: FileRoot, actor: FileActor, path: str, name: str) -> dict[str, Any]:
    """Make the folder *name* in the folder at *path*."""
    async with actor.audit_log("directory_create", root=root.name, parent_path=path, name=name) as details:
        _require_one_part(name, "Invalid directory name")
        folder = root.resolve(path, root.path) / name
        try:
            await run_in_file_executor(folder.mkdir, parents=True)
        except FileExistsError:
            raise HTTPException(status_code=409, detail="Directory already exists")
        directory_info = await _item_info(root, folder)
        details["path"] = directory_info.path
        return {"message": f"Directory '{name}' created successfully", "directory_info": directory_info}


async def delete_item(
    root: FileRoot, actor: FileActor, path: str, *, recursive: bool = False, force: bool = False
) -> dict[str, str]:
    """Delete a file, or a folder under the rule of ``api.file_manager_delete_guard``."""
    flags = {"recursive": recursive, "force": force}
    async with actor.audit_log("file.delete", root=root.name, path=path, **flags) as details:
        target = await _existing_item(root, path)
        if await run_in_file_executor(target.is_file):
            details.update(type="file", filename=target.name, size=(await run_in_file_executor(target.stat)).st_size)
            await run_in_file_executor(target.unlink)
            return {"message": f"File '{target.name}' deleted successfully"}
        entries = await run_in_file_executor(entry_count, target)
        details.update(type="directory", dirname=target.name, entries=entries)
        await require_deletable(root.path, target, path, entries, **flags)
        # A folder counted as empty was not checked further: rmdir keeps one that was filled in the meantime.
        await run_in_file_executor(shutil.rmtree if entries else Path.rmdir, target)
        contents = " and all contents" if entries else ""
        return {"message": f"Directory '{target.name}'{contents} deleted successfully"}
