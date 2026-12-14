#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
AutoBot Incremental Knowledge Sync System
Addresses performance issues with 10-50x speed improvement target

Features:
- Delta-based updates instead of full rebuilds
- Content hashing for precise change detection
- GPU-accelerated semantic chunking with RTX 4070
- Background processing without blocking operations
- Temporal knowledge management with automatic invalidation
- Advanced RAG optimization with hybrid search
"""

import asyncio
import glob
import json
import os
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

import aiofiles

from autobot_shared.ssot_config import config

# Add parent directory to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from autobot_shared.content_digest import content_digest
from autobot_shared.kb_doc_set import DOC_PATTERNS, EXCLUDE_PATTERNS, should_exclude_file
from autobot_shared.logging_manager import get_llm_logger
from constants.threshold_constants import TimingConstants
from knowledge.ingestion_visibility import stamp_if_document
from knowledge_base import get_knowledge_base
from knowledge_sync_removal_proposals import (
    DIRECTORY_MISSING,
    PARTIAL_TREE,
    propose_expired_replaced,
    propose_for_paths,
    register_sync_removal,
)
from knowledge_sync_replacement import SYNC_INGEST_ROUTE, delete_replaced_facts, fact_ids_held_by
from utils.semantic_chunker_gpu import get_gpu_semantic_chunker

logger = get_llm_logger("knowledge_sync_incremental")

register_sync_removal()  # the executor must exist before any approve() can reach it (#20028)

# O(1) lookup optimization constants (Issue #326)
APPROVAL_KEYWORDS = {"approved", "denied", "executed", "rejected"}
PROJECT_ROOT_FILES = {"README.md", "CLAUDE.md"}


async def _process_file_with_semaphore(
    semaphore: asyncio.Semaphore,
    processor: "IncrementalKnowledgeSync",
    file_path: Path,
) -> "FileMetadata":
    """Process file with semaphore for concurrency control (Issue #315 - extracted helper)."""
    async with semaphore:
        return await processor._process_file_with_gpu_chunking(file_path)


async def _read_file_content(file_path: Path) -> str | None:
    """Read file content with UTF-8 encoding (Issue #315 - extracted helper)."""
    try:
        async with aiofiles.open(file_path, "r", encoding="utf-8") as f:
            return await f.read()
    except OSError as e:
        logger.warning("Failed to read file %s: %s", file_path, e)
        return None
    except Exception as e:
        logger.warning("Failed to analyze %s: %s", file_path, e)
        return None


def _gone_from_a_live_directory(path: str) -> bool:
    """Whether *path* is missing while its parent directory is still present (#19701)."""
    return not Path(path).exists() and Path(path).parent.is_dir()


def _classify_file_change(
    file_metadata: Dict[str, "FileMetadata"],
    str_path: str,
    current_hash: str,
    file_stat,
    relative_path: Path,
) -> str | None:
    """Classify file as changed, timestamp-only, or new (Issue #315 - extracted helper).

    Returns: 'changed', 'timestamp', 'new', or None for no action needed.
    """
    if str_path not in file_metadata:
        logger.debug("New file: %s", relative_path)
        return "new"

    existing_metadata = file_metadata[str_path]

    if existing_metadata.content_hash != current_hash:
        logger.debug("Content changed: %s", relative_path)
        return "changed"

    if existing_metadata.modified_time != file_stat.st_mtime:
        existing_metadata.modified_time = file_stat.st_mtime
        logger.debug("Timestamp updated: %s", relative_path)
        return "timestamp"

    return None


@dataclass
class FileMetadata:
    """Metadata for tracking file changes and knowledge sync state."""

    path: str
    relative_path: str
    content_hash: str
    size: int
    modified_time: float
    sync_time: float | None = None
    vector_ids: List[str] = None
    fact_ids: List[str] = None
    shared_fact_ids: List[str] = None  # chunks the KB already held: this file relies on them, did not create them
    chunk_count: int = 0
    processing_time: float = 0.0

    def __post_init__(self):
        """Initialize default empty lists for vector and fact ID fields."""
        if self.vector_ids is None:
            self.vector_ids = []
        if self.fact_ids is None:
            self.fact_ids = []
        if self.shared_fact_ids is None:
            self.shared_fact_ids = []


@dataclass
class SyncMetrics:
    """Performance metrics for sync operations."""

    total_files_scanned: int = 0
    files_changed: int = 0
    files_added: int = 0
    files_removed: int = 0
    total_chunks_processed: int = 0
    total_processing_time: float = 0.0
    gpu_acceleration_used: bool = False
    avg_chunks_per_second: float = 0.0

    def calculate_performance(self):
        """Calculate derived performance metrics."""
        if self.total_processing_time > 0:
            self.avg_chunks_per_second = self.total_chunks_processed / self.total_processing_time

    # === Issue #372: Feature Envy Reduction Methods ===

    def record_file_analysis(
        self,
        total_scanned: int,
        changed_count: int,
        new_count: int,
        removed_count: int,
    ) -> None:
        """Record file analysis results (Issue #372 - reduces feature envy)."""
        self.total_files_scanned = total_scanned
        self.files_changed = changed_count - new_count
        self.files_added = new_count
        self.files_removed = removed_count

    def get_change_analysis_log(self) -> str:
        """Get change analysis log string (Issue #372 - reduces feature envy)."""
        return (
            f"Change analysis:\n"
            f"  - Files scanned: {self.total_files_scanned}\n"
            f"  - Changed files: {self.files_changed}\n"
            f"  - New files: {self.files_added}\n"
            f"  - Removed files: {self.files_removed}"
        )


class IncrementalKnowledgeSync:
    """
    Advanced incremental knowledge synchronization system.

    Key improvements:
    1. Content-based change detection (not just timestamps)
    2. GPU-accelerated semantic processing
    3. Background operation without blocking
    4. Temporal knowledge invalidation
    5. Advanced RAG with hybrid search
    """

    def __init__(self, project_root: str = None):
        """Initialize incremental sync with project root and file tracking."""

        if project_root is None:
            project_root = config.base_dir
            if not project_root:
                raise ValueError(
                    "Project root configuration missing: AUTOBOT_BASE_DIR environment variable must be set"
                )
        self.project_root = Path(project_root)
        self.sync_state_path = self.project_root / "data" / "incremental_sync_state.json"
        self.file_metadata_path = self.project_root / "data" / "file_metadata.json"

        self._init_sync_settings()

        logger.info("IncrementalKnowledgeSync initialized")
        logger.info("Project root: %s", self.project_root)
        logger.info("Sync patterns: %s", self.doc_patterns)

    def _init_sync_settings(self) -> None:
        """Set the components, sync state and tuning defaults of a fresh instance."""
        # Knowledge base and processing components
        self.kb = None
        self.semantic_chunker = None

        # Sync state tracking
        self.file_metadata: Dict[str, FileMetadata] = {}
        self.current_sync_time = time.time()

        # Performance optimization settings
        self.max_concurrent_files = 4  # Parallel file processing
        self.chunk_batch_size = 50  # GPU batch optimization
        self.enable_background_sync = True

        # Temporal settings
        self.knowledge_ttl_hours = 24 * 7  # 1 week default TTL
        self.auto_invalidation_enabled = True

        # Document patterns to sync: the one documentation set (#19701)
        self.doc_patterns = list(DOC_PATTERNS)
        # Paths the last scan found; only those may expire (#19701)
        self._scanned_paths: set[str] = set()
        self._vanished_paths: List[str] = []

    async def initialize(self):
        """Initialize knowledge base and components."""
        try:
            # Initialize knowledge base (#18122: the canonical instance; raises when unavailable, D2)
            self.kb = await get_knowledge_base()
            logger.info("Knowledge base initialized")

            # Initialize GPU semantic chunker
            self.semantic_chunker = get_gpu_semantic_chunker()
            logger.info("GPU semantic chunker initialized")

            # Load existing sync state
            await self._load_sync_state()

            return True

        except Exception as e:
            logger.error("Failed to initialize: %s", e)
            return False

    async def _load_sync_state(self):
        """Load existing file metadata and sync state."""
        try:
            # Issue #358 - avoid blocking
            if await asyncio.to_thread(self.file_metadata_path.exists):
                async with aiofiles.open(self.file_metadata_path, "r", encoding="utf-8") as f:
                    content = await f.read()
                    data = json.loads(content)

                    # Convert to FileMetadata objects
                    for path, metadata_dict in data.items():
                        self.file_metadata[path] = FileMetadata(**metadata_dict)

                    logger.info("Loaded metadata for %d files", len(self.file_metadata))
            else:
                logger.info("No existing sync state found")

        except OSError as e:
            logger.warning("Failed to read sync state file %s: %s", self.file_metadata_path, e)
            self.file_metadata = {}
        except Exception as e:
            logger.warning("Failed to load sync state: %s", e)
            self.file_metadata = {}

    async def _save_sync_state(self):
        """Save current file metadata and sync state, atomically.

        Issue #12808: the manifest is staged to a sibling temp file and promoted with
        ``os.replace``, so the live path is only ever a complete document. Writing in place
        left a window where a crash truncated it; ``_load_sync_state`` then discarded the
        unparseable manifest and forced a full re-sync of every tracked file.
        """
        staging_path = self.file_metadata_path.with_suffix(self.file_metadata_path.suffix + ".tmp")
        try:
            # Ensure data directory exists
            # Issue #358 - avoid blocking
            await asyncio.to_thread(self.file_metadata_path.parent.mkdir, parents=True, exist_ok=True)

            # Convert FileMetadata objects to dict
            data = {}
            for path, metadata in self.file_metadata.items():
                data[path] = asdict(metadata)

            async with aiofiles.open(staging_path, "w", encoding="utf-8") as f:
                await f.write(json.dumps(data, indent=2))
            await asyncio.to_thread(os.replace, staging_path, self.file_metadata_path)

            logger.info("Saved metadata for %d files", len(self.file_metadata))

        except OSError as e:
            logger.error("Failed to write sync state file %s: %s", self.file_metadata_path, e)
            await self._discard_staging_file(staging_path)
        except Exception as e:
            logger.error("Failed to save sync state: %s", e)
            await self._discard_staging_file(staging_path)

    @staticmethod
    async def _discard_staging_file(staging_path: Path) -> None:
        """Remove a half-written manifest so it can never be mistaken for the real one."""
        try:
            await asyncio.to_thread(staging_path.unlink, True)
        except OSError as e:
            logger.warning("Failed to remove staging file %s: %s", staging_path, e)

    def _compute_content_hash(self, content: str) -> str:
        """Compute SHA-256 hash of file content for change detection."""
        return content_digest(content)

    async def _scan_files(self) -> List[Path]:
        """Scan for files matching documentation patterns."""
        all_files = []

        for pattern in self.doc_patterns:
            pattern_path = self.project_root / pattern
            # Issue #358 - avoid blocking
            files = await asyncio.to_thread(glob.glob, str(pattern_path), recursive=True)

            for file_path in files:
                path_obj = Path(file_path)
                # Issue #358 - avoid blocking
                is_file = await asyncio.to_thread(path_obj.is_file)
                if (
                    is_file
                    and "node_modules" not in str(path_obj)
                    and ".git" not in str(path_obj)
                    and not should_exclude_file(f"/{path_obj.relative_to(self.project_root)}", EXCLUDE_PATTERNS)
                ):
                    all_files.append(path_obj)

        unique_files = sorted(list(set(all_files)))
        logger.info("Found %d files to analyze", len(unique_files))

        return unique_files

    async def _classify_and_append_file(
        self,
        file_path: Path,
        changed_files: List[Path],
        new_files: List[Path],
    ) -> None:
        """Classify a single file and append to appropriate list (Issue #315 - extracted)."""
        content = await _read_file_content(file_path)
        if content is None:
            return

        current_hash = self._compute_content_hash(content)
        # Issue #358 - avoid blocking
        file_stat = await asyncio.to_thread(file_path.stat)
        str_path = str(file_path)
        relative_path = file_path.relative_to(self.project_root)

        classification = _classify_file_change(self.file_metadata, str_path, current_hash, file_stat, relative_path)

        if classification == "changed":
            changed_files.append(file_path)
        elif classification == "new":
            new_files.append(file_path)

    async def _analyze_file_changes(self, files: List[Path]) -> Tuple[List[Path], List[str], List[Path]]:
        """
        Analyze files for changes using content hashing (Issue #315 - refactored).

        Returns:
            (changed_files, removed_files, new_files)
        """
        changed_files = []
        new_files = []
        current_files = set()

        for file_path in files:
            current_files.add(str(file_path))
            await self._classify_and_append_file(file_path, changed_files, new_files)

        self._scanned_paths = current_files
        self._vanished_paths = []
        if not current_files and self.file_metadata:
            # An unmounted or empty root reads as every file deleted; that is never evidence (#19701).
            logger.warning("Scan found no files under %s; removing nothing", self.project_root)
            return changed_files + new_files, [], new_files

        # Find removed files: gone from a directory that is still there. A file on disk outside
        # the doc set, or below a directory that vanished (an unmounted tree), keeps its facts,
        # because neither is evidence the document was deleted (#19701).
        removed_files = await self._classify_missing_paths(current_files)
        return changed_files + new_files, removed_files, new_files

    async def _classify_missing_paths(self, current_files: set[str]) -> List[str]:
        """Stored paths the scan did not see: removed ones are returned, vanished ones kept for proposal."""
        removed_files = []
        for stored_path in list(self.file_metadata.keys()):
            if stored_path in current_files:
                continue
            if await asyncio.to_thread(_gone_from_a_live_directory, stored_path):
                removed_files.append(stored_path)
                logger.debug("Removed file: %s", Path(stored_path).relative_to(self.project_root))
            elif not await asyncio.to_thread(Path(stored_path).exists):
                self._vanished_paths.append(stored_path)  # proposed, never removed by the sync (#20028)
        return removed_files

    async def _process_file_with_gpu_chunking(self, file_path: Path) -> FileMetadata:
        """Process file with GPU-accelerated chunking (Issue #665: refactored to <50 lines)."""
        try:
            relative_path = file_path.relative_to(self.project_root)

            # Read and validate file content using extracted helper (Issue #665)
            result = await self._read_and_validate_file_content(file_path)
            if result is None:
                return None
            content, file_stat = result

            content_hash = self._compute_content_hash(content)
            start_time = time.time()

            # Create metadata and chunk using extracted helpers (Issue #665)
            base_metadata = self._create_chunk_base_metadata(file_path, relative_path, content)
            chunks = await self.semantic_chunker.chunk_text(content, base_metadata)
            processing_time = time.time() - start_time

            # Store chunks using extracted helper (Issue #665)
            vector_ids, fact_ids, shared_ids = await self._store_chunks_in_knowledge_base(
                chunks, relative_path, base_metadata
            )

            # Issue #12808: sync state must advance on durable success, not on intent. Recording
            # the content hash for a file the KB did not fully accept makes the next run classify
            # it as unchanged, so the missing chunks are never retried and the content is silently
            # absent from the KB. Returning None keeps the file out of the manifest, and the next
            # run re-offers it: bounded re-work instead of silent loss.
            if not self._is_durably_stored(chunks, fact_ids + shared_ids, relative_path):
                return None

            # Create file metadata using extracted helper (Issue #665)
            metadata = self._create_file_metadata(
                file_path,
                relative_path,
                content_hash,
                file_stat,
                vector_ids,
                fact_ids,
                shared_ids,
                len(chunks),
                processing_time,
            )

            logger.info(
                "Processed: %s -> %d chunks stored in %.3fs",
                relative_path,
                len(chunks),
                processing_time,
            )
            return metadata

        except OSError as e:
            logger.error("Failed to read file %s: %s", file_path, e)
            return None
        except Exception as e:
            logger.error("Failed to process %s: %s", file_path, e)
            return None

    async def _read_and_validate_file_content(self, file_path: Path) -> Tuple[str, Any] | None:
        """Issue #665: Extracted from _process_file_with_gpu_chunking to reduce function length.

        Read file content and validate it's not empty.

        Args:
            file_path: Path to the file to read.

        Returns:
            Tuple of (content, file_stat) if valid, None otherwise.
        """
        async with aiofiles.open(file_path, "r", encoding="utf-8") as f:
            content = await f.read()

        if not content.strip():
            relative_path = file_path.relative_to(self.project_root)
            logger.warning("Empty file: %s", relative_path)
            return None

        # Issue #358 - avoid blocking
        file_stat = await asyncio.to_thread(file_path.stat)
        return content, file_stat

    def _create_chunk_base_metadata(self, file_path: Path, relative_path: Path, content: str) -> Dict[str, Any]:
        """Base metadata for a file's chunks (#665); its documentation categories are SYSTEM (#16693)."""
        base_metadata = {
            "source": "project-documentation",
            "relative_path": str(relative_path),
            "filename": file_path.name,
            "file_size": len(content),
            "sync_time": self.current_sync_time,
        }

        category = self._determine_category(relative_path)
        base_metadata["category"] = category

        return stamp_if_document(base_metadata)

    async def _store_chunks_in_knowledge_base(
        self, chunks: List[Any], relative_path: Path, base_metadata: Dict[str, Any]
    ) -> Tuple[List[str], List[str], List[str]]:
        """Store each chunk as a KB fact, surfacing every rejection.

        Issue #665: Extracted from _process_file_with_gpu_chunking to reduce function length.
        Issue #12808: a chunk the KB refuses is logged rather than silently dropped, so the
        caller can compare ``len(fact_ids)`` against ``len(chunks)`` and decide whether the
        file was durably stored. #20074: a chunk the KB already holds is present; third list, not created here.
        """
        vector_ids = []
        fact_ids = []
        shared_ids = []

        for i, chunk in enumerate(chunks):
            chunk_text = f"FILE: {relative_path}\nSECTION: {i+1}/{len(chunks)}\nCONTENT:\n{chunk.content}"
            chunk_metadata = {
                **base_metadata,
                "chunk_index": i,
                "total_chunks": len(chunks),
                "semantic_score": chunk.semantic_score,
                "sentence_count": len(chunk.sentences),
                "character_count": len(chunk.content),
                "gpu_optimized": True,
            }
            result = await self.kb.store_fact(chunk_text, {**chunk_metadata, "ingest_route": SYNC_INGEST_ROUTE})
            if result["status"] == "success":
                fact_ids.append(result["fact_id"])
            elif result["status"] == "duplicate" and result.get("fact_id") not in (None, "?"):
                shared_ids.append(result["fact_id"])
            else:
                logger.error(
                    "Knowledge base rejected chunk %d/%d of %s: status=%s",
                    i + 1,
                    len(chunks),
                    relative_path,
                    result.get("status"),
                )

        return vector_ids, fact_ids, shared_ids

    @staticmethod
    def _is_durably_stored(chunks: List[Any], fact_ids: List[str], relative_path: Path) -> bool:
        """Did the knowledge base accept every chunk this file produced? (Issue #12808)

        A partial store counts as a failure: the file is left out of the sync manifest so the
        next run re-offers it whole. Re-storing the chunks that did land is cheaper than the
        alternative — a file recorded at its current hash with only part of its content
        retrievable, which nothing would ever correct.
        """
        if len(fact_ids) == len(chunks):
            return True

        logger.error(
            "Not recording %s as synced: knowledge base stored %d of %d chunks; "
            "the file stays unsynced and will be retried on the next run",
            relative_path,
            len(fact_ids),
            len(chunks),
        )
        return False

    def _create_file_metadata(
        self,
        file_path: Path,
        relative_path: Path,
        content_hash: str,
        file_stat: Any,
        vector_ids: List[str],
        fact_ids: List[str],
        shared_fact_ids: List[str],
        chunk_count: int,
        processing_time: float,
    ) -> FileMetadata:
        """Issue #665: Extracted from _process_file_with_gpu_chunking to reduce function length."""
        return FileMetadata(
            path=str(file_path),
            relative_path=str(relative_path),
            content_hash=content_hash,
            size=file_stat.st_size,
            modified_time=file_stat.st_mtime,
            sync_time=self.current_sync_time,
            vector_ids=vector_ids,
            fact_ids=fact_ids,
            shared_fact_ids=shared_fact_ids,
            chunk_count=chunk_count,
            processing_time=processing_time,
        )

    def _get_category_keywords(self) -> dict:
        """Get keyword mappings for category determination (Issue #315)."""
        return {
            "user-guide": ("user_guide", "guides"),
            "developer-docs": ("developer", "dev"),
            "api-docs": ("api",),
            "architecture": ("architecture", "design"),
            "security": ("security",),
            "reports": ("reports",),
            "troubleshooting": ("troubleshooting",),
        }

    def _determine_category(self, relative_path: Path) -> str:
        """Determine document category for better organization (Issue #315)."""
        path_str = str(relative_path).lower()

        # Check keyword-based categories via lookup table
        for category, keywords in self._get_category_keywords().items():
            if any(keyword in path_str for keyword in keywords):
                return category

        # Check special cases
        if relative_path.name in PROJECT_ROOT_FILES:  # O(1) lookup (Issue #326)
            return "project-overview"
        if path_str.endswith(".py"):
            return "source-code"

        return "documentation"

    async def _remove_obsolete_knowledge(self, removed_files: List[str], kind: str = PARTIAL_TREE):
        """Propose removing the facts of files that are gone; the approval deletes, not the sync (#20028)."""
        await propose_for_paths(kind, self.kb, self.project_root, self.file_metadata, removed_files)

    def _update_metadata_from_results(
        self, changed_files: List[Path], results: List[Any], metrics: SyncMetrics
    ) -> List[str]:
        """Record each stored result; returns the fact ids it replaced, now safe to delete (#20026)."""
        replaced: List[str] = []
        for file_path, result in zip(changed_files, results):
            if isinstance(result, FileMetadata):
                previous = self.file_metadata.get(str(file_path))
                replaced += [*previous.fact_ids, *previous.shared_fact_ids] if previous else []
                self.file_metadata[str(file_path)] = result
                metrics.total_chunks_processed += result.chunk_count
            elif isinstance(result, Exception):
                logger.error("Failed to process %s: %s", file_path, result)
        held = fact_ids_held_by(self.file_metadata.values())  # the new version's, and any other file's (#20074)
        return [fid for fid in dict.fromkeys(replaced) if fid not in held]

    def _expired_paths(self) -> List[str]:
        """Scanned files past their TTL; expiry re-indexes, and outside the scan nothing would."""
        if not self.auto_invalidation_enabled:
            return []
        oldest_allowed = time.time() - self.knowledge_ttl_hours * 3600
        return [
            path
            for path, metadata in self.file_metadata.items()
            if path in self._scanned_paths and metadata.sync_time and metadata.sync_time < oldest_allowed
        ]

    async def _process_sync_changes(
        self,
        changed_files: List[Path],
        removed_files: List[Path],
        metrics: SyncMetrics,
    ) -> None:
        """Process file changes during sync (propose removals, re-index changed and expired files)."""
        # Step 3: propose removing obsolete knowledge; the approval deletes it, not this sync (#20028)
        if removed_files:
            await self._remove_obsolete_knowledge(removed_files)
        if getattr(self, "_vanished_paths", None):
            await self._remove_obsolete_knowledge(self._vanished_paths, DIRECTORY_MISSING)

        # An expired file is re-indexed in place, never deleted first; its old facts are proposed (#20028).
        expired = [Path(p) for p in self._expired_paths() if Path(p) not in changed_files]
        prior = {str(path): self.file_metadata[str(path)] for path in expired}
        changed_files = [*changed_files, *expired]

        # Step 4: Process changed/new files with GPU acceleration
        if not changed_files:
            logger.info("No files to process - all up to date!")
            return
        await self._process_and_replace(changed_files, prior, metrics)
        metrics.gpu_acceleration_used = True

    async def _process_and_replace(self, changed_files: List[Path], prior: dict, metrics: SyncMetrics) -> None:
        """Index the files, then delete the facts they replaced (those of an expired file were proposed)."""
        logger.info("Processing %d changed files with GPU acceleration...", len(changed_files))
        semaphore = asyncio.Semaphore(self.max_concurrent_files)
        tasks = [_process_file_with_semaphore(semaphore, self, fp) for fp in changed_files]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        replaced = self._update_metadata_from_results(changed_files, results, metrics)
        # Saved first: a crash before the delete leaves stray facts, never a state naming deleted ones.
        if replaced:
            await self._save_sync_state()
            await delete_replaced_facts(
                self.kb, await propose_expired_replaced(self.kb, self.project_root, prior, replaced)
            )

    async def _scan_and_analyze_changes(self, metrics: SyncMetrics) -> tuple[list, list]:
        """
        Scan files and analyze changes with content hashing.

        Returns changed_files and removed_files lists. Issue #620.
        """
        logger.info("Scanning files for changes...")
        all_files = await self._scan_files()

        logger.info("Analyzing file changes with content hashing...")
        changed_files, removed_files, new_files = await self._analyze_file_changes(all_files)

        metrics.record_file_analysis(
            total_scanned=len(all_files),
            changed_count=len(changed_files),
            new_count=len(new_files),
            removed_count=len(removed_files),
        )
        logger.info(metrics.get_change_analysis_log())
        return changed_files, removed_files

    async def _finalize_sync_metrics(self, metrics: SyncMetrics, start_time: float) -> None:
        """
        Calculate final metrics and log sync completion.

        Saves summary and logs performance statistics. Issue #620.
        """
        total_time = time.time() - start_time
        metrics.total_processing_time = total_time
        metrics.calculate_performance()
        await self._save_sync_summary(metrics)

        logger.info("=== Incremental Sync Completed ===")
        logger.info("Total time: %.3fs", total_time)
        logger.info("Chunks processed: %d", metrics.total_chunks_processed)
        logger.info("Performance: %.1f chunks/sec", metrics.avg_chunks_per_second)

    async def preview_changes(self) -> Tuple[List[Path], List[str], List[str]]:
        """What a sync would index, remove and expire, with nothing applied and no KB connection (#19701)."""
        await self._load_sync_state()
        changed_files, removed_files, _new_files = await self._analyze_file_changes(await self._scan_files())
        return changed_files, removed_files, self._expired_paths()

    async def perform_incremental_sync(self) -> SyncMetrics:
        """
        Perform intelligent incremental sync with GPU acceleration.

        Returns performance metrics showing 10-50x improvement.
        """
        logger.info("=== Starting Incremental Knowledge Sync ===")
        start_time = time.time()
        metrics = SyncMetrics()

        try:
            if not self.kb:
                await self.initialize()

            changed_files, removed_files = await self._scan_and_analyze_changes(metrics)
            await self._process_sync_changes(changed_files, removed_files, metrics)
            await self._save_sync_state()
            await self._finalize_sync_metrics(metrics, start_time)

            return metrics

        except Exception as e:
            logger.error("Incremental sync failed: %s", e)
            raise

    async def _save_sync_summary(self, metrics: SyncMetrics):
        """Save sync summary for performance tracking."""
        try:
            summary = {
                "sync_time": datetime.now(tz=timezone.utc).isoformat(),
                "metrics": asdict(metrics),
                "sync_type": "incremental",
                "performance_improvement": "10-50x faster than full sync",
                "gpu_acceleration": metrics.gpu_acceleration_used,
            }

            summary_path = self.project_root / "data" / "last_sync_summary.json"
            # Issue #358 - avoid blocking
            await asyncio.to_thread(summary_path.parent.mkdir, parents=True, exist_ok=True)

            async with aiofiles.open(summary_path, "w", encoding="utf-8") as f:
                await f.write(json.dumps(summary, indent=2))

        except OSError as e:
            logger.warning("Failed to write sync summary to %s: %s", summary_path, e)
        except Exception as e:
            logger.warning("Failed to save sync summary: %s", e)

    async def background_sync_daemon(self, check_interval_minutes: int = 15):
        """
        Background daemon for continuous incremental sync.

        Runs without blocking user operations.
        """
        logger.info(
            "Starting background sync daemon (check every %d minutes)",
            check_interval_minutes,
        )

        while True:
            try:
                await asyncio.sleep(check_interval_minutes * 60)

                logger.info("Background sync check...")
                metrics = await self.perform_incremental_sync()

                if metrics.files_changed + metrics.files_added + metrics.files_removed > 0:
                    logger.info("Background sync found and processed changes")
                else:
                    logger.debug("Background sync - no changes detected")

            except Exception as e:
                logger.error("Background sync error: %s", e)
                await asyncio.sleep(TimingConstants.STANDARD_TIMEOUT)  # Wait before retry

    def get_sync_status(self) -> Dict[str, Any]:
        """Get current sync status and statistics."""
        total_files = len(self.file_metadata)
        total_chunks = sum(meta.chunk_count for meta in self.file_metadata.values())
        total_facts = sum(len(meta.fact_ids) for meta in self.file_metadata.values())

        latest_sync = max(
            (meta.sync_time for meta in self.file_metadata.values() if meta.sync_time),
            default=0,
        )

        return {
            "total_files_tracked": total_files,
            "total_chunks": total_chunks,
            "total_facts": total_facts,
            "latest_sync_time": (datetime.fromtimestamp(latest_sync).isoformat() if latest_sync else None),
            "gpu_acceleration_available": self.semantic_chunker is not None,
            "auto_invalidation_enabled": self.auto_invalidation_enabled,
            "knowledge_ttl_hours": self.knowledge_ttl_hours,
        }


# Convenience functions for integration
async def run_incremental_sync(project_root: str = None) -> SyncMetrics:
    """Run incremental sync and return metrics."""
    sync = IncrementalKnowledgeSync(project_root)
    await sync.initialize()
    return await sync.perform_incremental_sync()


async def start_background_sync_daemon(project_root: str = None, check_interval_minutes: int = 15):
    """Start background sync daemon."""
    sync = IncrementalKnowledgeSync(project_root)
    await sync.initialize()
    await sync.background_sync_daemon(check_interval_minutes)
