# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Knowledge Base Documents Management Module

Contains the DocumentsMixin class for document processing, ingestion,
and file operations.
"""

import asyncio
import json
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

from autobot_shared.logging_manager import get_logger
from knowledge.ingestion_visibility import is_unowned
from knowledge.ownership import VisibilityLevel
from knowledge.quarantine import EXPORT_AUDIT_ACTOR, read_every_fact
from knowledge.source_copies import WATCH_SOURCE
from knowledge.write_scope import guard_caller_metadata

if TYPE_CHECKING:
    pass

logger = get_logger(__name__)


def _is_nobodys(metadata: Dict[str, Any]) -> bool:
    """True for a fact that no person, group or organisation owns and that is not private."""
    return is_unowned(metadata) and metadata.get("visibility") in (None, "", VisibilityLevel.SYSTEM)


def _is_the_watchers(metadata: Dict[str, Any]) -> bool:
    """True for what a watched folder stored and no person has taken over."""
    return metadata.get("source") == WATCH_SOURCE and _is_nobodys(metadata)


class DocumentsMixin:
    """
    Document management mixin for knowledge base.

    Provides document operations:
    - Add documents, split into chunks that share a document id (#17830)
    - Process files (PDF, TXT, MD)
    - Directory ingestion
    - Export all data
    - Librarian functionality

    Key Features:
    - Automatic chunking (``autobot_shared.doc_chunking``) and vectorization
    - Partial-success ingest: a time-budget overrun keeps stored chunks (#17986)
    - Multiple file format support
    - Category extraction
    """

    async def add_document(
        self,
        content: str,
        metadata: Dict[str, Any] = None,
        doc_id: str | None = None,
    ) -> Dict[str, Any]:
        """
        Add a document to the knowledge base with async processing.

        Args:
            content: Document content
            metadata: Document metadata
            doc_id: The document's own ID, for one that is stored again when it changes. Its text is then kept
                apart from the same text elsewhere (#24057). Without one, an identical document is found again.

        Returns:
            Result dictionary: ``status`` ("success" | "partial" | "timeout" | "error"),
            plus ``chunks_stored`` / ``chunks_total`` for multi-chunk
            documents. A ``partial`` document keeps its stored chunks; retrying with the
            same ``doc_id`` resumes after them.
        """
        from knowledge.document_ingest import ingest_document
        from utils.knowledge_base_timeouts import kb_timeouts

        if not content.strip():
            return {"status": "error", "message": "Empty content provided"}

        try:
            # The budget is per document, enforced between and inside chunks, so a
            # timeout keeps the chunks already stored and reports "partial" (#17986).
            return await ingest_document(
                self,
                content,
                metadata if metadata is not None else {},
                doc_id,
                kb_timeouts.document_add,
            )
        except Exception as e:
            logger.error("Document addition failed: %s", e)
            return {"status": "error", "message": "Document operation failed"}

    async def identical_document(
        self, chunks: List[str], metadata: Dict[str, Any], digest: str
    ) -> tuple[str, bool] | None:
        """``(id, unfinished)`` of a document of exactly these *chunks*, stored without an id of its own (#24057).

        Only one whose every chunk may answer this write (#18122): the write goes over them. One that is not whole
        counts when it is the writer's own and its ingest record says it stopped part-way through this text (by its
        *digest*), so pushing a long text again goes on with it. A document stored before named ones were marked
        counts as well.
        """
        from knowledge import fact_store  # lazy: pulls SQLAlchemy in
        from knowledge.document_ingest import chunk_fact_id, stopped_part_way
        from knowledge.source_copies import OWN_COPY

        writer = (guard_caller_metadata(dict(metadata)) or {}).get("owner_id")
        digests = [fact_store.content_hash(chunk) for chunk in chunks]
        for fact_id, stored in await fact_store.facts_for_content_hash(digests[0]):
            if stored.get(OWN_COPY) or stored.get("chunk_index") != 0 or stored.get("chunk_count") != len(chunks):
                continue
            ids = [chunk_fact_id(fact_id, index) for index in range(len(chunks))]
            held = await fact_store.digests_and_metadata(ids)
            if any(i in held and held[i][0] != expected for i, expected in zip(ids, digests)):
                continue
            own = all(about.get("owner_id") == writer for _digest, about in held.values())
            unfinished = own and await stopped_part_way(self, fact_id, digest)
            if len(held) < len(ids) and not unfinished:
                continue
            if all([await self._answers_write(i, about, metadata) for i, (_digest, about) in held.items()]):
                return fact_id, unfinished
        return None

    async def document_of_watched_file(self, folder_id: str, file_path: str, new_id: str) -> str:
        """The id to store a watched file's text under: that of its last document, else *new_id* (#24057).

        Never a document of which any part belongs to a person by now, or that a person wrote with the same keys: the
        file's text would replace theirs. When that is the one under *new_id*, the file gets another id.
        """
        from knowledge import fact_store  # lazy: pulls SQLAlchemy in

        documents: Dict[str, List[Dict[str, Any]]] = {}
        for fact_id, about in await fact_store.facts_of_watched_file(folder_id, file_path):
            documents.setdefault(about.get("document_id") or fact_id, []).append(about)
        last_stored = {
            document: max(str(about.get("timestamp") or "") for about in parts) for document, parts in documents.items()
        }
        for document in sorted(last_stored, key=last_stored.__getitem__, reverse=True):
            if await self._is_the_files(document):
                return document
        while new_id in documents or not await self._is_the_files(new_id):
            # the same next id for two events at once
            new_id = str(uuid.uuid5(uuid.NAMESPACE_URL, new_id))
        return new_id

    async def watched_file_facts(
        self, folder_id: str, file_path: str
    ) -> Tuple[List[List[Tuple[str, Dict[str, Any]]]], int]:
        """What goes when a watched file goes, and how many facts stay because a person's by now (#24407).

        One list per document, of ``(fact id, row as judged)``: a delete checks the owner at the delete, so each
        row goes to ``delete_fact_if_unchanged`` (#24415).
        """
        from knowledge import fact_store  # lazy: pulls SQLAlchemy in

        documents: Dict[str, List[str]] = {}
        for fact_id, about in await fact_store.facts_of_watched_file(folder_id, file_path):
            documents.setdefault(about.get("document_id") or fact_id, []).append(fact_id)
        gone: List[List[Tuple[str, Dict[str, Any]]]] = []
        kept = 0
        for document, fact_ids in documents.items():
            rows = [(i, row) for i in fact_ids if (row := await fact_store.load_fact(i)) is not None]
            if not all(_is_the_watchers(row["metadata"]) for _, row in rows) or not await self._is_the_files(document):
                kept += len(rows)
            elif rows:
                gone.append(rows)
        return gone, kept

    async def _is_the_files(self, document: str) -> bool:
        """Whether a file's text may replace *document*: nothing stored under its ids is a person's.

        Looked up by id: a part whose path was changed or removed is not found by the file's path, and one past the
        present number of chunks would be written over once the file grows.
        """
        from knowledge import fact_store  # lazy: pulls SQLAlchemy in
        from knowledge.document_ingest import chunk_id_prefix

        parts = await fact_store.metadata_of_document(document, chunk_id_prefix(document))
        return all(_is_the_watchers(about) for about in parts)

    async def stored_chunk_count(self, doc_id: str) -> int:
        """How many chunks the document stored under *doc_id* says it has; 0 when there is none in chunks (#24057)."""
        stored = await self._read_fact_for_write(doc_id)
        metadata = stored[1] if stored else {}
        return int(metadata.get("chunk_count") or 0) if metadata.get("document_id") == doc_id else 0

    async def _add_document_internal(
        self,
        content: str,
        metadata: Dict[str, Any] = None,
        doc_id: str | None = None,
    ) -> Dict[str, Any]:
        """Internal document addition implementation.

        Issue #1252: Ensures provenance source_type defaults to 'manual_upload'
        for documents added via this path unless caller already specified it.
        """
        if metadata is None:
            metadata = {}
        metadata.setdefault("source_type", "manual_upload")
        metadata.setdefault("verification_status", "unverified")
        return await self.store_fact(content, metadata, doc_id)

    async def export_all_data(
        self, output_dir: str = "data/exports", audit_actor: str = EXPORT_AUDIT_ACTOR
    ) -> Dict[str, Any]:
        """
        Export all knowledge base data to JSON files.

        Args:
            output_dir: Directory to save exports
            audit_actor: The human who asked; named in the quarantine-read audit entry (#19163)

        Returns:
            Dict with export status and file paths
        """
        try:
            output_path = Path(output_dir)
            # Issue #358 - avoid blocking
            await asyncio.to_thread(output_path.mkdir, parents=True, exist_ok=True)

            # Export facts
            facts = await read_every_fact(self, audit_actor)
            facts_file = output_path / "facts.json"
            await asyncio.to_thread(
                facts_file.write_text,
                json.dumps(facts, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

            return {
                "status": "success",
                "facts_exported": len(facts),
                "facts_file": str(facts_file),
            }

        except Exception as e:
            logger.error("Export failed: %s", e)
            return {"status": "error", "message": "Document operation failed"}

    def extract_category_names(self, facts: List[Dict[str, Any]]) -> List[str]:
        """Extract unique category names from facts"""
        categories = set()
        for fact in facts:
            metadata = fact.get("metadata", {})
            if "category" in metadata:
                categories.add(metadata["category"])
        return sorted(list(categories))

    async def add_document_from_file(
        self, file_path: str, category: str = "general", metadata: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        """
        Add a document from a file.

        #14333: this used to claim PDF support in its docstring and then call
        ``read_text(encoding="utf-8")``, which reads a PDF as UTF-8 — raising on
        the binary header or, worse, storing mojibake. Extraction now goes
        through DocumentExtractor, so the advertised formats are the handled
        ones: PDF, DOC/DOCX, plain text (including CSV #16785), JSON and HTML
        (#16785), and the spreadsheet / presentation / OpenDocument set it
        delegates to DocumentParser.

        Args:
            file_path: Path to the file
            category: Document category
            metadata: Additional metadata

        Returns:
            Dict with status
        """
        try:
            file_path_obj = Path(file_path)
            # Issue #358 - avoid blocking
            if not await asyncio.to_thread(file_path_obj.exists):
                return {"status": "error", "message": "File not found"}

            content, problem = await self._read_for_ingest(file_path_obj)
            if problem:
                return {"status": "error", "message": problem}

            # Prepare metadata
            if metadata is None:
                metadata = {}
            metadata["category"] = category
            metadata["source_file"] = str(file_path)
            metadata["filename"] = file_path_obj.name

            # Store document
            result = await self.add_document(content, metadata)

            return result

        except Exception as e:
            logger.error("Failed to add document from file %s: %s", file_path, e)
            return {"status": "error", "message": "Document operation failed"}

    async def _discover_documents(self, dir_path: Path, pattern: str | None) -> List[Path]:
        """List the files in *dir_path* worth attempting.

        Without an explicit pattern this uses DocumentExtractor's own notion of
        what it supports, so discovery and extraction cannot disagree — a
        discovery pass that skips a handled format is a silently smaller ingest
        that reports success.
        """
        from utils.document_extractors import DocumentExtractor

        if pattern:
            return await asyncio.to_thread(lambda: list(dir_path.glob(pattern)))

        def _scan() -> List[Path]:
            return [
                path
                for path in sorted(dir_path.glob("*"))
                if path.is_file() and DocumentExtractor.is_supported_format(path)
            ]

        return await asyncio.to_thread(_scan)

    async def _read_for_ingest(self, file_path: Path) -> tuple[str, str | None]:
        """``(text, None)``, or ``("", why the file cannot be ingested)``."""
        try:
            content = await self._extract_file_text(file_path)
        except (ValueError, FileNotFoundError) as exc:
            # #14564: a supported file that fails to parse is not an unsupported type.
            logger.warning("Extraction failed for %s: %s", file_path.name, exc)
            reason = str(exc).replace(str(file_path), file_path.name)  # no directory in the reply
            return "", f"Failed to read {file_path.suffix} file: {reason}"
        if content is None:
            return "", f"Unsupported file type: {file_path.suffix}"
        if not content.strip():
            # A file that parsed cleanly and yielded nothing is the scanned-PDF
            # shape (#13884); storing it would be a silently empty document.
            return "", "No extractable text content"
        return content, None

    async def _extract_file_text(self, file_path: Path) -> str | None:
        """Extract text for any supported format, or None if unsupported; a parse failure raises.

        Single entry point on purpose — the batch path had its own
        ``read_text`` while five other extractors existed elsewhere (#13893).
        """
        from utils.document_extractors import DocumentExtractor

        if not DocumentExtractor.is_supported_format(file_path):
            return None
        return await DocumentExtractor.extract_from_file(file_path)

    async def _validate_directory(self, dir_path: str) -> Path | None:
        """Validate directory exists and is accessible (Issue #398: extracted)."""
        dir_path_obj = Path(dir_path)
        exists = await asyncio.to_thread(dir_path_obj.exists)
        is_dir = await asyncio.to_thread(dir_path_obj.is_dir) if exists else False
        return dir_path_obj if exists and is_dir else None

    async def _process_file_with_semaphore(
        self, semaphore: asyncio.Semaphore, file_path: Path, category: str
    ) -> Dict[str, Any]:
        """Process single file with semaphore-controlled concurrency (Issue #398: extracted)."""
        async with semaphore:
            try:
                return await self.add_document_from_file(str(file_path), category=category)
            except Exception:
                return {"status": "error", "message": "Document operation failed"}

    def _count_results(self, results: List[Any]) -> tuple:
        """Count success and error results (Issue #398: extracted)."""
        success_count = 0
        error_count = 0
        for result in results:
            if isinstance(result, Exception):
                error_count += 1
            elif result.get("status") == "success":
                success_count += 1
            else:
                error_count += 1
        return success_count, error_count

    async def add_documents_from_directory(
        self, dir_path: str, category: str = "general", pattern: str | None = None
    ) -> Dict[str, Any]:
        """Add documents from a directory (Issue #398: refactored).

        #14333: ``pattern`` defaulted to ``"*.txt"``, so a directory of PDFs
        ingested nothing and reported ``total_files: 0`` — a successful-looking
        no-op. With no pattern the discovery set is now every format
        DocumentExtractor can actually handle. An explicit pattern still wins,
        for callers that mean to narrow it.
        """
        try:
            dir_path_obj = await self._validate_directory(dir_path)
            if not dir_path_obj:
                return {"status": "error", "message": "Directory not found"}

            files = await self._discover_documents(dir_path_obj, pattern)
            logger.info("Found %d ingestible file(s) in %s", len(files), dir_path_obj.name)

            semaphore = asyncio.Semaphore(10)
            results = await asyncio.gather(
                *[self._process_file_with_semaphore(semaphore, f, category) for f in files], return_exceptions=True
            )

            success_count, error_count = self._count_results(results)
            return {
                "status": "success",
                "total_files": len(files),
                "success_count": success_count,
                "error_count": error_count,
            }

        except Exception as e:
            logger.error("Failed to add documents from directory %s: %s", dir_path, e)
            return {"status": "error", "message": "Document operation failed"}

    async def get_librarian(self) -> Dict[str, Any]:
        """
        Get librarian stats and information.

        Returns:
            Dict with librarian information
        """
        try:
            stats = await self.get_stats()
            return {
                "status": "online",
                "total_facts": stats.get("total_facts", 0),
                "total_documents": stats.get("total_documents", 0),
                "categories": stats.get("categories", []),
            }
        except Exception as e:
            logger.error("Failed to get librarian info: %s", e)
            return {"status": "error", "message": "Document operation failed"}

    async def get_document_count(self) -> int:
        """Return how many documents the knowledge base holds (#13569).

        Delegates to ``get_stats()["total_documents"]`` instead of counting
        independently. "Document count" already has one definition in this
        codebase and a second one would be free to drift from it:
        ``StatsMixin._populate_redis_stats`` sets ``total_documents``,
        ``total_vectors`` and ``total_chunks`` from the same vector-store entry
        count, because ``add_document`` routes through ``store_fact`` and writes
        exactly one embedding per document -- so documents, chunks and
        collection entries are one number on this class, not three.

        The other counter here answers a different question: ``_count_facts``
        scans Redis ``fact:*`` keys, which ``get_stats`` publishes separately as
        ``total_facts``. Returning that from a method named for documents would
        be correct about facts and wrong about the thing it is called.

        Returns:
            Document count; ``0`` when stats are unavailable (``get_stats``
            already degrades to a zeroed payload rather than raising).
        """
        stats = await self.get_stats()
        return stats.get("total_documents", 0)

    # Method references needed from other mixins
    async def store_fact(self, content: str, metadata: Dict[str, Any], fact_id: str):
        """Store fact - implemented in facts mixin"""
        raise NotImplementedError("Should be implemented in composed class")

    async def get_all_facts(self):
        """Get all facts - implemented in facts mixin"""
        raise NotImplementedError("Should be implemented in composed class")

    async def get_stats(self):
        """Get stats - implemented in stats mixin"""
        raise NotImplementedError("Should be implemented in composed class")
