# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Resolve an index request to the path to index (Issue #398 + #1133), split from endpoints/indexing.py."""

from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import HTTPException

from autobot_shared.security.path_validator import PROJECT_ALLOWED_ROOTS, validate_path

if TYPE_CHECKING:
    from .endpoints.indexing import IndexCodebaseRequest


class _SyncNeeded:
    """Sentinel returned when a code source needs syncing before indexing."""

    def __init__(self, source):
        self.source = source


async def _validate_and_get_path(
    request: "IndexCodebaseRequest",
) -> "str | _SyncNeeded":
    """Validate request and return the resolved index path (Issue #398 + #1133).

    Returns the path string when ready. Returns a ``_SyncNeeded`` sentinel when
    the source's clone directory does not exist and a sync must run first.
    """
    if request.source_id:
        from ..source_storage import get_source

        source = await get_source(request.source_id)
        if source is None:
            raise HTTPException(
                status_code=404,
                detail=f"Source {request.source_id} not found",
            )
        if not source.clone_path:
            from ..source_models import SourceStatus
            from ..source_paths import make_clone_path

            source.clone_path = make_clone_path(source.id)
            source.status = SourceStatus.SYNCING
            from ..source_storage import save_source as _save

            await _save(source)

        if not Path(source.clone_path).is_dir():
            return _SyncNeeded(source)

        return source.clone_path
    if request.root_path:
        try:
            safe_path_str = validate_path(request.root_path, must_exist=True, allowed_roots=PROJECT_ALLOWED_ROOTS)
            target_path = Path(safe_path_str)
        except (ValueError, PermissionError):
            raise HTTPException(
                status_code=400,
                detail="Invalid or inaccessible path",
            )
        try:
            if not target_path.is_dir():
                raise HTTPException(
                    status_code=400,
                    detail="Path is not a directory",
                )
        except OSError:
            raise HTTPException(
                status_code=400,
                detail="Cannot access path",
            )
        return str(target_path.resolve())
    # Unreachable through the route: the request model refuses a body naming neither.
    raise HTTPException(status_code=400, detail="exactly one of source_id and root_path is required")
