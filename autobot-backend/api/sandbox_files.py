# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Sandbox File Management API

Provides file management endpoints scoped to the sandbox root directory.
The same file manager as api/files.py (``api.file_manager``), rooted at sandbox_files_root.

GH#7409
"""

from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request

from api import file_manager
from api.file_manager import FileActor, FileRoot
from api.files import MAX_FILE_SIZE, _check_file_permission, validate_and_resolve_path
from api.schemas_code import (
    FileSandboxCreateDirResponse,
    FileSandboxDeleteResponse,
    FileSandboxPreviewResponse,
    FileSandboxRenameResponse,
    FileSandboxStatsResponse,
    FileSandboxTreeResponse,
    FileSandboxViewResponse,
)
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from dependencies import provide_security_layer as get_security_layer
from utils.paths_manager import ensure_data_directory, get_data_path


# Computing the Path is side-effect-free; only directory creation is
# deferred off import time (#14217) — see api.files.ensure_sandbox_root.
# Resolved per call so a redirected data root is honoured (#22259).
def sandbox_files_root() -> Path:
    """Return the absolute sandbox-files root under the current data root."""
    return get_data_path("sandbox_files_root").resolve()


_sandbox_root_ready: Path | None = None


def ensure_sandbox_files_root() -> None:
    """Create the sandbox root directory on first use, not on import (#14217)."""
    global _sandbox_root_ready
    root = sandbox_files_root()
    if _sandbox_root_ready != root:
        ensure_data_directory()
        root.mkdir(parents=True, exist_ok=True)
        _sandbox_root_ready = root


router = APIRouter(dependencies=[Depends(ensure_sandbox_files_root)])


async def _check_permission(request: Request, permission: str) -> dict:
    return await _check_file_permission(request, permission)


def _file_root() -> FileRoot:
    """This router's root, read once per request."""
    return FileRoot("sandbox", sandbox_files_root(), "/api/sandbox/files/view", validate_and_resolve_path)


@router.get("/view/{file_path:path}", response_model=FileSandboxViewResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="sandbox_view_file",
    error_code_prefix="SANDBOX_FILES",
)
async def view_file(request: Request, file_path: str):
    """View file content (for text files) or get file metadata."""
    await _check_permission(request, "view")
    return await file_manager.view_file(_file_root(), file_path)


@router.post("/rename", response_model=FileSandboxRenameResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="sandbox_rename_file",
    error_code_prefix="SANDBOX_FILES",
)
async def rename_file_or_directory(
    request: Request, path: str = Form(...), new_name: str = Form(...), security_layer=Depends(get_security_layer)
):
    """Rename a file or directory within the sandbox."""
    actor = FileActor(request, await _check_permission(request, "upload"), security_layer)
    return await file_manager.rename_item(_file_root(), actor, path, new_name)


@router.get("/preview", response_model=FileSandboxPreviewResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="sandbox_preview_file",
    error_code_prefix="SANDBOX_FILES",
)
async def preview_file(request: Request, path: str):
    """Get file preview with content and metadata."""
    await _check_permission(request, "view")
    return await file_manager.preview_file(_file_root(), path)


@router.delete("/delete", response_model=FileSandboxDeleteResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="sandbox_delete_file",
    error_code_prefix="SANDBOX_FILES",
)
async def delete_file(
    request: Request,
    path: str,
    recursive: bool = False,
    force: bool = False,
    security_layer=Depends(get_security_layer),
):
    """Delete a file or directory within the sandbox.

    A non-empty directory needs `recursive`, and one holding uncommitted work
    needs `force` on top of it -- see #15777.
    """
    actor = FileActor(request, await _check_permission(request, "delete"), security_layer)
    return await file_manager.delete_item(_file_root(), actor, path, recursive=recursive, force=force)


@router.post("/create_directory", response_model=FileSandboxCreateDirResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="sandbox_create_directory",
    error_code_prefix="SANDBOX_FILES",
)
async def create_directory(
    request: Request, path: str = Form(...), name: str = Form(...), security_layer=Depends(get_security_layer)
):
    """Create a new directory within the sandbox."""
    actor = FileActor(request, await _check_permission(request, "upload"), security_layer)
    return await file_manager.create_folder(_file_root(), actor, path, name)


@router.get("/tree", response_model=FileSandboxTreeResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="sandbox_get_directory_tree",
    error_code_prefix="SANDBOX_FILES",
)
async def get_directory_tree(request: Request, path: str = ""):
    """Get directory tree structure."""
    await _check_permission(request, "view")
    return await file_manager.directory_tree(_file_root(), path)


@router.get("/stats", response_model=FileSandboxStatsResponse)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="sandbox_get_file_stats",
    error_code_prefix="SANDBOX_FILES",
)
async def get_file_stats(request: Request):
    """Get file system statistics for the sandbox root."""
    await _check_permission(request, "view")
    return await file_manager.directory_stats(_file_root(), MAX_FILE_SIZE)
