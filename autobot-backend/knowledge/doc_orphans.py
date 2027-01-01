# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which documentation entries have lost their file, and whether that answer is believable (#24433)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from autobot_shared.env_registry import env
from knowledge.source_file import FILE_MISSING, FILE_PRESENT, source_file_state

ROOT_UNREADABLE_REASON = "documentation_root_unreadable"
SHARE_TOO_LARGE_REASON = "orphan_share_too_large"


@dataclass
class OrphanScan:
    """One pass over the collection; *judged* counts the entries whose file was found or found missing."""

    scanned: int = 0
    judged: int = 0
    ids: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)

    def refusal(self) -> str | None:
        """Why nothing may be removed: too much of the index looks orphaned to be true."""
        if len(set(self.paths)) <= env("AUTOBOT_KNOWLEDGE_ORPHAN_ALWAYS_REMOVE_FILES"):
            return None
        share = len(self.ids) / self.judged
        return SHARE_TOO_LARGE_REASON if share > env("AUTOBOT_KNOWLEDGE_ORPHAN_MAX_SHARE") else None


def scan_orphans(collection: Any, root: Path) -> OrphanScan:
    """Judge every entry of *collection* against the files below *root*; one look per distinct path."""
    from utils.chromadb_client import get_all_paginated

    page = get_all_paginated(collection, include=["metadatas"])
    ids = page.get("ids") or []
    scan, states = OrphanScan(scanned=len(ids)), {}
    for doc_id, meta in zip(ids, page.get("metadatas") or []):
        path = (meta or {}).get("file_path") or (meta or {}).get("path")  # "path": the legacy key
        if not path:
            continue
        if path not in states:
            states[path] = source_file_state(path, root)
        if states[path] in (FILE_PRESENT, FILE_MISSING):
            scan.judged += 1
        if states[path] == FILE_MISSING:
            scan.ids.append(doc_id)
            scan.paths.append(path)
    return scan


def still_missing(ids: list[str], paths: list[str], root: Path) -> list[str]:
    """The *ids* whose file is still missing on a second look, taken right before they are deleted."""
    states = {path: source_file_state(path, root) for path in set(paths)}
    return [doc_id for doc_id, path in zip(ids, paths) if states[path] == FILE_MISSING]
