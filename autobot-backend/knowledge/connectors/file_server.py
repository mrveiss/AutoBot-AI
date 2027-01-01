# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
File Server Connector

Issue #1254: Ingests content from a mounted directory (NFS, SMB, local).
Supports plain-text formats: .txt, .md, .json, .csv, .py, .html.
PDF and DOCX are logged as warnings and skipped (future extension point).
"""

import asyncio
import fnmatch
import hashlib
import io
import mimetypes
import os
from datetime import datetime, timezone
from pathlib import Path
from stat import S_ISREG
from typing import List, Optional

from autobot_shared.key_material import is_key_material
from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_file_names import is_secret_file_name
from knowledge.connectors.base import AbstractConnector
from knowledge.connectors.listing import listing_cut_short, listing_passes_over
from knowledge.connectors.models import (
    ChangeInfo,
    ConnectorConfig,
    ContentResult,
    SourceInfo,
    SourceLeftOut,
)
from knowledge.connectors.registry import ConnectorRegistry
from utils.file_categorization import SKIP_DIRS
from utils.file_types import TEXT_FILE_EXTENSIONS
from utils.text_chunking import chunk_text

logger = get_logger(__name__)

# File extensions this connector can read as plain text: the canonical text set
# (utils.file_types). Binary office formats are NOT in it; see _SKIP_EXTENSIONS.
_SUPPORTED_EXTENSIONS = TEXT_FILE_EXTENSIONS


def _is_supported_suffix(path: Path) -> bool:
    """The one readable-suffix rule (case-insensitive), shared by default discovery and the reader (#19915)."""
    return path.suffix.lower() in _SUPPORTED_EXTENSIONS


def _effective_patterns(config: ConnectorConfig, key: str) -> Optional[List[str]]:
    """The glob list for *key*, or None for "use the defaults" (#22442).

    1. The top-level list wins when it has a non-blank entry (nothing read it before, so an empty one is "unset").
    2. Else a ``config.config[key]`` that is present is used raw: ``[]`` keeps its meaning (all files / no excludes).
    3. Else None: the defaults.
    """
    top = [p.strip() for p in getattr(config, key, None) or [] if isinstance(p, str) and p.strip()]
    if top:
        return top
    if key in config.config:
        return list(config.config[key] or [])
    return None


# Extensions we recognise but skip with an explicit warning
_SKIP_EXTENSIONS = {".pdf", ".docx", ".doc", ".xls", ".xlsx", ".pptx"}


def _text_of(file_path: Path) -> Optional[str]:
    """The text of a file; None when it cannot be read. A private key is left out, whatever its name is (#24146)."""
    try:
        data = file_path.read_bytes()
    except Exception as exc:
        logger.error("Failed to read %s: %s", file_path, exc)
        return None
    if is_key_material(data):
        raise SourceLeftOut(f"{file_path} holds a private key or a keystore")
    return io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", errors="replace").read()


@ConnectorRegistry.register("file_server")
class FileServerConnector(AbstractConnector):
    """Connector for local or network-mounted file directories.

    Config keys (all under ``config.config``):
        base_path (str): Absolute path to the root directory.
        include_patterns (list[str]): Glob patterns to include; ``**`` or ``*`` means every file.
            Absent means all supported text files; an explicit empty list means every file.
            A top-level list with a non-blank entry wins over this key.
        exclude_patterns (list[str]): Glob patterns to exclude.
            Absent means the default excludes (skip dirs, minified bundles); an explicit empty list excludes nothing.
        max_file_size_mb (int): Skip files larger than this. Default 10.
    """

    connector_type = "file_server"
    # Issue #4421: zero-config — needs only a mount point, no credentials.
    tier = 0

    @classmethod
    def output_schema(cls) -> dict:
        """Issue #8147: JSONSchema for FileServerConnector ContentResult.metadata."""
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "name": {"type": "string"},
                "relative_path": {"type": "string"},
                "extension": {"type": "string"},
                "connector_id": {"type": "string"},
            },
            "required": ["path", "name", "extension"],
        }

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        cfg = config.config
        self._base_path = Path(cfg.get("base_path", ""))
        # None = default discovery by the reader's own suffix rule (#19339, #19915); `[]` includes every file.
        # Operator-supplied patterns keep case-sensitive fnmatch semantics; `**` or `*` includes everything.
        self._include_patterns: Optional[List[str]] = _effective_patterns(config, "include_patterns")
        # Default excludes: the canonical skip dirs (as whole path components, so a
        # root-level `node_modules/` is caught too) and minified bundles. A top-level or explicit
        # `exclude_patterns` (even `[]`) replaces both: the operator then owns the list (#19339, #22442).
        exclude = _effective_patterns(config, "exclude_patterns")
        self._exclude_patterns: List[str] = exclude if exclude is not None else ["*.min.*"]
        self._skip_dirs = frozenset() if exclude is not None else SKIP_DIRS
        self._max_size_bytes: int = int(cfg.get("max_file_size_mb", 10)) * 1024 * 1024

    # ------------------------------------------------------------------
    # AbstractConnector interface
    # ------------------------------------------------------------------

    async def test_connection(self) -> bool:
        """Return True if base_path exists and is readable."""
        try:
            exists = await asyncio.to_thread(self._base_path.exists)
            if not exists:
                self.logger.warning("base_path does not exist: %s", self._base_path)
                return False
            is_dir = await asyncio.to_thread(self._base_path.is_dir)
            if not is_dir:
                self.logger.warning("base_path is not a directory: %s", self._base_path)
                return False
            # Quick readable check
            await asyncio.to_thread(list, self._base_path.iterdir())
            return True
        except PermissionError as exc:
            self.logger.error("Permission denied on base_path %s: %s", self._base_path, exc)
            return False
        except Exception as exc:
            self.logger.error("test_connection failed: %s", exc)
            return False

    async def discover_sources(self) -> List[SourceInfo]:
        """Scan base_path recursively and return a SourceInfo per matching file."""
        return await asyncio.to_thread(self._scan_files_sync)

    async def fetch_content(self, source_id: str) -> ContentResult | None:
        """Read and return file content for *source_id* (which is the file path)."""
        return await asyncio.to_thread(self._read_file_sync, source_id)

    async def detect_changes(self, since: datetime | None = None) -> List[ChangeInfo]:
        """Compare current file mtimes against *since* and report changes."""
        sources = await self.discover_sources()
        changes: List[ChangeInfo] = []

        for src in sources:
            if since is None or src.last_modified > since:
                change_type = "modified" if since is not None else "added"
                changes.append(
                    ChangeInfo(
                        source_id=src.source_id,
                        change_type=change_type,
                        timestamp=src.last_modified,
                        details={"path": src.path, "size_bytes": src.size_bytes},
                        version="%s %d" % (src.last_modified.isoformat(), src.size_bytes),
                    )
                )

        self.logger.info(
            "detect_changes: %d changes found (since=%s)",
            len(changes),
            since,
        )
        return changes

    # ------------------------------------------------------------------
    # Internal sync helpers
    # ------------------------------------------------------------------

    def _matches_include(self, rel_path: str) -> bool:
        """Return True if rel_path is included: by suffix rule by default, else by fnmatch patterns."""
        if self._include_patterns is None:
            return _is_supported_suffix(Path(rel_path))
        if not self._include_patterns:
            return True
        return any(fnmatch.fnmatch(rel_path, pat) for pat in self._include_patterns)

    def _matches_exclude(self, rel_path: str) -> bool:
        """Return True if rel_path is under a skipped dir, names a secret, or matches an exclude pattern.

        A secret-shaped file name is skipped always, even under an explicit exclude list: default
        discovery reads every text suffix, so ``credentials.json`` would otherwise be ingested (#19339).
        """
        if self._skip_dirs.intersection(Path(rel_path).parts[:-1]) or is_secret_file_name(Path(rel_path).name):
            return True
        return any(fnmatch.fnmatch(rel_path, pat) for pat in self._exclude_patterns)

    def _leads_to_excluded(self, file_path: Path) -> bool:
        """Whether *file_path* is a link to a file that is skipped under its own name, or to nothing (#24146)."""
        if not file_path.is_symlink():
            return False
        try:
            target, base = file_path.resolve(strict=True), self._base_path.resolve()
        except (OSError, RuntimeError):
            return True
        inside = target.is_relative_to(base)
        # Above the base, or beside it, a folder name such as "build" says nothing (utils.file_categorization).
        if inside and self._skip_dirs.intersection(target.relative_to(base).parts[:-1]):
            return True
        return any(is_secret_file_name(part) for part in (target.relative_to(base) if inside else target).parts)

    def _build_source_id(self, file_path: Path) -> str:
        """Derive a stable source_id from the absolute file path."""
        return hashlib.sha256(str(file_path).encode("utf-8")).hexdigest()[:32]

    def _scan_files_sync(self) -> List[SourceInfo]:
        """Blocking directory walk — run via asyncio.to_thread (Issue #1254).

        ``Path.rglob`` and ``Path.is_file`` say nothing about what they could not look at, so the walk reports each
        folder it cannot list, and each file is looked up once (#24391).
        """
        sources: List[SourceInfo] = []
        for folder, subfolders, names in os.walk(self._base_path, onerror=self._note_unlisted):
            subfolders[:] = [name for name in subfolders if name not in self._skip_dirs]
            denied: OSError | None = None
            for file_path in (Path(folder, name) for name in names):
                try:
                    source = self._source_at(file_path)
                except FileNotFoundError:  # removed since the folder was read
                    continue
                except PermissionError as exc:  # a folder that may be listed and not gone into: once for all of them
                    denied = exc
                except OSError as exc:
                    rel = file_path.relative_to(self._base_path)
                    listing_cut_short(logger, "the file %s cannot be looked up (%s)" % (rel, type(exc).__name__))
                else:
                    if source is not None:
                        sources.append(source)
            if denied is not None:
                self._note_unread(Path(folder), denied)

        logger.debug("Scanned %d sources from %s", len(sources), self._base_path)
        return sources

    def _note_unlisted(self, exc: OSError) -> None:
        """What the walk tells about a folder it could not list. An error without a name came in the middle of one."""
        self._note_unread(Path(exc.filename) if exc.filename else self._base_path, exc)

    def _note_unread(self, folder: Path, exc: OSError) -> None:
        """Say that *folder* was not read: a gap, unless it is a subfolder that this account has no right to (#24391).

        On a file server such a subfolder is often meant to be closed, and it may stay so for good. Any other error,
        such as a share that does not answer, may be over at the next run, which then has to ask again.
        """
        if folder == self._base_path:
            listing_cut_short(logger, "the folder %s is not available (%s)" % (folder, type(exc).__name__))
            return
        rel = folder.relative_to(self._base_path).as_posix()
        if isinstance(exc, FileNotFoundError) or any(fnmatch.fnmatch(f"{rel}/", p) for p in self._exclude_patterns):
            return
        if isinstance(exc, PermissionError):
            listing_passes_over(logger, "the folder %s, which may not be read" % rel)
        else:
            listing_cut_short(logger, "the folder %s cannot be read (%s)" % (rel, type(exc).__name__))

    def _source_at(self, file_path: Path) -> SourceInfo | None:
        """The source for one file; None for one that is not taken in. Raises the OSError of a failed look at it."""
        rel = str(file_path.relative_to(self._base_path))
        if self._matches_exclude(rel) or self._leads_to_excluded(file_path) or not self._matches_include(rel):
            return None
        ext = file_path.suffix.lower()
        if ext in _SKIP_EXTENSIONS:
            logger.debug("Skipping unsupported format: %s", file_path)
            return None

        found = file_path.stat()
        if not S_ISREG(found.st_mode):
            return None
        if found.st_size > self._max_size_bytes:
            logger.debug("Skipping oversized file (%d bytes > %d): %s", found.st_size, self._max_size_bytes, file_path)
            return None
        return SourceInfo(
            source_id=self._build_source_id(file_path),
            name=file_path.name,
            path=str(file_path),
            content_type=mimetypes.guess_type(str(file_path))[0] or "text/plain",
            size_bytes=found.st_size,
            last_modified=datetime.fromtimestamp(found.st_mtime, tz=timezone.utc),
            metadata={"relative_path": rel, "extension": ext},
        )

    def _read_file_sync(self, source_id: str) -> ContentResult | None:
        """Blocking file read — run via asyncio.to_thread (Issue #1254)."""
        # source_id is a hash; we must scan to find the matching path
        sources = self._scan_files_sync()
        target = next((s for s in sources if s.source_id == source_id), None)
        if target is None:
            logger.warning("source_id not found in scan: %s", source_id)
            return None

        file_path = Path(target.path)
        ext = file_path.suffix.lower()

        if not _is_supported_suffix(file_path):
            logger.warning("Unsupported extension '%s' for %s", ext, file_path)
            return None

        text = _text_of(file_path)
        if text is None:
            return None
        chunks = chunk_text(text, max_chars=2000)

        return ContentResult(
            source_id=source_id,
            content=text,
            content_type=target.content_type,
            metadata={
                "path": target.path,
                "name": target.name,
                "relative_path": target.metadata.get("relative_path", ""),
                "extension": ext,
                "connector_id": self.config.connector_id,
            },
            chunks=chunks,
        )
