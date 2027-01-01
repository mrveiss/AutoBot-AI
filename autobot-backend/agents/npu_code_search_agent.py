# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
NPU-Powered Code Search Agent

A high-performance agent that uses NPU acceleration with Redis for searching
through codebases. Combines OpenVINO NPU optimization with Redis indexing
for fast semantic code search.
"""

import asyncio
import hashlib
import json
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List

import aiofiles

from api.source_scope import require_source_id, source_scoped_prefix
from autobot_shared.embedding_model import EmbeddingUnavailableError, raise_if_embedding_refused
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client, get_redis_client
from autobot_shared.security.path_validator import (
    PROJECT_ALLOWED_ROOTS,
    opens_as_named,
    opens_within,
    validate_path,
    validate_project_path,
)
from autobot_shared.security.redaction import sanitize_log_value
from autobot_shared.singleton_factory import lazy_singleton
from code_embedding_generator import get_code_embedding_generator
from constants.ttl_constants import TTL_1_HOUR, TTL_24_HOURS
from knowledge.search_filters import SYSTEM_SCOPE, KbPrincipal
from npu_semantic_search import get_npu_search_engine
from utils.file_categorization import SKIP_DIRS
from worker_node import WorkerNode

from .base_agent import AgentRequest
from .npu_code_search_patterns import (
    LANGUAGE_PATTERNS,
    extract_code_elements,
    extract_element_code,
    language_name_for_extension,
    source_kb_filters,
)
from .npu_code_search_reader import cache_reader, serialize_results
from .npu_code_search_status import fetch_index_status
from .standardized_agent import ActionHandler, StandardizedAgent

logger = get_logger(__name__)

# Issue #380: Module-level tuple for code element types
_CODE_ELEMENT_TYPES = ("functions", "classes", "imports", "variables")

_IGNORED_DIRS = frozenset(SKIP_DIRS)  # Issue #380: canonical ignored dirs for code search


@dataclass
class NpuCodeSearchResult:
    """Result of code search operation"""

    file_path: str
    content: str
    line_number: int
    confidence: float
    context_lines: List[str]
    metadata: Dict[str, Any]


@dataclass
class SearchStats:
    """Search performance statistics"""

    total_files_indexed: int
    search_time_ms: float
    npu_acceleration_used: bool
    redis_cache_hit: bool
    results_count: int


class NPUCodeSearchAgent(StandardizedAgent):
    """
    NPU-accelerated code search agent using Redis for indexing.

    Features:
    - NPU-accelerated semantic similarity (when available)
    - Redis-based indexing for fast lookups
    - Multi-language code understanding
    - Context-aware search results
    - Performance monitoring

    Issue #281: Extracted helper methods for initialization.
    """

    @staticmethod
    def _get_supported_extensions() -> set:
        """Get set of supported file extensions for code search."""
        return {
            ".py",
            ".js",
            ".ts",
            ".jsx",
            ".tsx",
            ".java",
            ".cpp",
            ".c",
            ".h",
            ".cs",
            ".rb",
            ".go",
            ".rs",
            ".php",
            ".swift",
            ".kt",
            ".scala",
            ".clj",
            ".elm",
            ".hs",
            ".ml",
            ".sh",
            ".bash",
            ".zsh",
            ".ps1",
            ".yaml",
            ".yml",
            ".json",
            ".xml",
            ".html",
            ".css",
            ".scss",
            ".less",
            ".sql",
            ".r",
            ".m",
            ".pl",
            ".lua",
            ".vim",
            ".md",
        }

    @staticmethod
    def _get_action_handlers() -> Dict[str, ActionHandler]:
        """Get action handlers for the agent."""
        return {
            "search_code": ActionHandler(
                handler_method="handle_search_code",
                required_params=["query", "source_id"],
                optional_params=["max_results", "file_patterns"],
                description="Search for code using NPU-accelerated semantic search",
            ),
            "index_directory": ActionHandler(
                handler_method="handle_index_directory",
                required_params=["directory", "source_id"],
                optional_params=["force_reindex"],
                description="Index a directory for code search",
            ),
            "get_capabilities": ActionHandler(
                handler_method="handle_get_capabilities",
                description="Get agent capabilities",
            ),
        }

    @staticmethod
    def _get_language_patterns() -> Dict[str, Dict[str, str]]:
        """Get language-specific code patterns for parsing.

        Issue #16173: patterns moved to `npu_code_search_patterns.py`; this
        stays as a thin wrapper because the class-level call is pinned by test.
        """
        return LANGUAGE_PATTERNS

    def _init_communication(self) -> None:
        """Initialize communication protocol for agent-to-agent messaging."""
        try:
            asyncio.get_running_loop()
            # A running loop exists — schedule as a task
            asyncio.create_task(self.initialize_communication(self.capabilities))
        except RuntimeError:
            logger.debug("Event loop not available, will initialize communication later")

    def __init__(self):
        """
        Initialize the NPU code search agent.

        Issue #281: Refactored from 135 lines to use extracted helper methods.
        """
        super().__init__("npu_code_search")
        self.logger = get_logger(f"{__name__}.{self.__class__.__name__}")

        # Redis setup
        self.redis_client = get_redis_client(async_client=False)
        self.redis_async_client = None  # Lazy init (#2725)
        # Worker node for NPU capabilities
        self.worker_node = WorkerNode()
        self.npu_search_engine = None  # NPU Semantic Search Engine (Issue #68)
        # Search configuration
        self.index_prefix = "autobot:code:index:"
        self.search_cache_prefix = "autobot:search:cache:"
        self.cache_ttl = TTL_1_HOUR
        self._index_locks: dict[str, asyncio.Lock] = {}  # one per source id (#20402)
        self._npu_by_source: dict[str, bool] = {}  # did a source's last search use the NPU (#20402)
        # NPU optimization
        self.npu_available = False
        self.openvino_core = None
        self._init_npu()

        # Define capabilities
        self.capabilities = [
            "code_search",
            "semantic_similarity",
            "npu_acceleration",
            "redis_indexing",
            "file_indexing",
            "pattern_matching",
        ]

        # Register action handlers and initialize data
        self.register_actions(self._get_action_handlers())
        self.supported_extensions = self._get_supported_extensions()
        self.language_patterns = self._get_language_patterns()
        self.stats = SearchStats(0, 0.0, False, False, 0)

        # Initialize communication protocol
        self._init_communication()

    def _init_npu(self):
        """Initialize NPU acceleration if available"""
        try:
            # Check worker capabilities for NPU
            capabilities = self.worker_node.detect_capabilities()
            self.npu_available = capabilities.get("openvino_npu_available", False)

            if self.npu_available:
                from openvino.runtime import Core

                self.openvino_core = Core()
                npu_devices = capabilities.get("openvino_npu_devices", [])
                self.logger.info("🚀 NPU acceleration initialized: %s", npu_devices)
            else:
                self.logger.info("NPU acceleration not available, using CPU fallback")

        except Exception as e:
            self.logger.warning("Failed to initialize NPU: %s", e)
            self.npu_available = False

    async def _ensure_redis(self):
        """Lazy-init async Redis client on first use (#2725)."""
        if self.redis_async_client is None:
            self.redis_async_client = await get_async_redis_client()

    async def _ensure_search_engine_initialized(self):
        """Lazy-initialize NPU semantic search engine when needed (Issue #68)"""
        if self.npu_search_engine is None:
            self.logger.info("Initializing NPU Semantic Search Engine...")
            self.npu_search_engine = await get_npu_search_engine()
            self.logger.info("✅ NPU Semantic Search Engine initialized")

    async def handle_search_code(self, request: AgentRequest) -> Dict[str, Any]:
        """Handle code search action"""
        query = request.payload["query"]
        max_results = request.payload.get("max_results", 10)
        source_id = request.payload.get("source_id")

        results = await self.search_code(query=query, max_results=max_results, source_id=source_id)

        return {
            "search_results": [
                {
                    "file_path": r.file_path,
                    "content": r.content,
                    "line_number": r.line_number,
                    "confidence": r.confidence,
                    "context_lines": r.context_lines,
                    "metadata": r.metadata,
                }
                for r in results
            ]
        }

    async def handle_index_directory(self, request: AgentRequest) -> Dict[str, Any]:
        """Handle directory indexing action"""
        directory = str(validate_project_path(request.payload["directory"]))
        force_reindex = request.payload.get("force_reindex", False)
        stats = await self.index_codebase(directory, force_reindex, source_id=request.payload.get("source_id"))
        return {"indexing_stats": stats}

    async def handle_get_capabilities(self, request: AgentRequest) -> Dict[str, Any]:
        """Handle capabilities request"""
        return {"capabilities": self.capabilities}

    def _get_system_prompt(self) -> str:
        """Return agent system prompt."""
        return (
            "You are an NPU-accelerated code search assistant. "
            "Search codebases semantically across multiple programming languages "
            "and return precise, context-aware results."
        )

    def get_capabilities(self) -> List[str]:
        """Return list of capabilities this agent supports"""
        return self.capabilities

    def declared_scopes(self, request: AgentRequest) -> List[str]:
        """The code-index rebuild this run will touch, if it rebuilds one (#15950).

        Only `index_directory` declares; searches are reads and take no claim. The scope
        is a hash of the directory, never the directory: a raw path would reach the
        `work_claim_acquired` events an operator's browser sees (#15949), and two runs
        indexing the same tree still collide on the hash, the only collision that matters.
        """
        if request.action != "index_directory":
            return []
        directory = (request.payload or {}).get("directory")
        if not directory:
            return []
        digest = hashlib.md5(str(directory).encode(), usedforsecurity=False).hexdigest()[:16]
        return [f"project:code-index-{digest}"]

    def _is_ignored_dir(self, dirname: str) -> bool:
        """Check if directory should be ignored (Issue #334 - extracted helper)."""
        return dirname.startswith(".") or dirname in _IGNORED_DIRS  # Issue #380: use module constant

    def _is_supported_file(self, filename: str) -> bool:
        """Check if file has supported extension (Issue #334 - extracted helper)."""
        return any(filename.endswith(ext) for ext in self.supported_extensions)

    async def _index_directory_files(
        self, root: str, files: list, root_path: str, errors: list, source_id: str | None = None
    ) -> tuple:
        """Index files in a directory (Issue #334 - extracted helper)."""
        indexed = 0
        skipped = 0
        for file in files:
            path = os.path.join(root, file)
            if not (self._is_supported_file(file) and opens_within(path, root_path)):
                skipped += 1
                if self._is_supported_file(file) and not opens_as_named(path):
                    self.logger.debug("Skipped, read under another spelling: %s", sanitize_log_value(path))
                continue
            relative_path = os.path.relpath(path, root_path)
            try:
                await self._index_file(path, relative_path, root_path, source_id)
                indexed += 1
                if indexed % 100 == 0:
                    self.logger.info("Indexed %s files...", indexed)
            except Exception as e:
                errors.append(f"{relative_path}: {str(e)}")
                self.logger.error("Failed to index %s: %s", path, e)
        return indexed, skipped

    def _scope(self, source_id: str | None) -> str:
        """The key prefix of ONE source's index: roots of two sources never share a key (#20402)."""
        return source_scoped_prefix(self.index_prefix, source_id)

    def _index_lock(self, scope: str) -> asyncio.Lock:
        """The lock serialising index runs of one source (#20402)."""
        return self._index_locks.setdefault(scope, asyncio.Lock())

    def _get_index_key(self, root_path: str, source_id: str | None) -> str:
        """Generate the source's index key for a root path (Issue #398: extracted)."""
        return f"{self._scope(source_id)}meta:{hashlib.md5(root_path.encode(), usedforsecurity=False).hexdigest()}"

    async def _store_index_metadata(self, index_key: str, root_path: str, indexed_files: int) -> None:
        """Store indexing metadata to Redis (Issue #398: extracted)."""
        metadata = {
            "root_path": root_path,
            "indexed_files": indexed_files,
            "timestamp": time.time(),
            "npu_available": self.npu_available,
        }
        await asyncio.to_thread(self.redis_client.setex, index_key, TTL_24_HOURS, json.dumps(metadata))

    def _build_index_result(
        self, indexed_files: int, skipped_files: int, errors: list, execution_time: float, index_key: str
    ) -> Dict[str, Any]:
        """Build indexing result dict (Issue #398: extracted)."""
        return {
            "status": "success",
            "indexed_files": indexed_files,
            "skipped_files": skipped_files,
            "errors": errors[:10],
            "execution_time": execution_time,
            "index_key": index_key,
        }

    async def index_codebase(
        self, root_path: str, force_reindex: bool = False, *, source_id: str | None = None
    ) -> Dict[str, Any]:
        """Index a codebase under ``source_id``'s keys (Issue #398, #20402); runs of one source are serialised."""
        scope = self._scope(source_id)  # refuse an unscoped index before touching anything
        async with self._index_lock(scope):
            return await self._index_codebase_locked(root_path, force_reindex, source_id)

    async def _index_tree(self, root_path: str, errors: list, source_id: str | None) -> tuple:
        """Walk ``root_path`` and index every file; return (indexed, skipped) counts."""
        indexed_files = skipped_files = 0
        for root, dirs, files in os.walk(root_path):
            dirs[:] = [d for d in dirs if not self._is_ignored_dir(d)]
            indexed, skipped = await self._index_directory_files(root, files, root_path, errors, source_id)
            indexed_files += indexed
            skipped_files += skipped
        return indexed_files, skipped_files

    async def _index_codebase_locked(
        self, root_path: str, force_reindex: bool, source_id: str | None
    ) -> Dict[str, Any]:
        """The index run itself; callers hold the source's lock."""
        start_time = time.time()
        indexed_files = skipped_files = 0
        errors: list = []

        try:
            if not opens_as_named(root_path):
                raise ValueError("Path is outside allowed directories")
            root_path = str(validate_path(root_path, allowed_roots=PROJECT_ALLOWED_ROOTS))
            self.logger.info("Starting codebase indexing: %s", root_path)
            index_key = self._get_index_key(root_path, source_id)

            already_indexed = await asyncio.to_thread(self.redis_client.exists, index_key)
            if not force_reindex and already_indexed:
                self.logger.info("Codebase already indexed, use force_reindex=True to re-index")
                return {"status": "already_indexed", "index_key": index_key}

            indexed_files, skipped_files = await self._index_tree(root_path, errors, source_id)
            await self._store_index_metadata(index_key, root_path, indexed_files)
            execution_time = time.time() - start_time
            self.logger.info("Indexing complete: %d files in %.2fs", indexed_files, execution_time)
            return self._build_index_result(indexed_files, skipped_files, errors, execution_time, index_key)

        except Exception as e:
            self.logger.error("Codebase indexing failed: %s", e)
            return {"status": "error", "error": "Codebase indexing failed", "indexed_files": indexed_files}

    def _build_file_index_data(
        self, relative_path: str, language: str, content: str, elements: Dict[str, List], root_path: str
    ) -> Dict[str, Any]:
        """Build file index data dict (Issue #398: extracted)."""
        return {
            "file_path": relative_path,
            "root_path": root_path,
            "language": language,
            "content_hash": hashlib.sha256(content.encode()).hexdigest(),
            "line_count": len(content.splitlines()),
            "elements": elements,
            "indexed_at": time.time(),
        }

    def _store_file_to_redis(
        self,
        file_key: str,
        language_key: str,
        index_data_json: str,
        relative_path: str,
        elements: Dict[str, List],
        scope: str,
        root_path: str,
    ) -> None:
        """Store file index to Redis under the source's ``scope`` prefix (Issue #398, #20402)."""
        self.redis_client.setex(file_key, TTL_24_HOURS, index_data_json)
        self.redis_client.sadd(language_key, relative_path)
        self.redis_client.expire(language_key, TTL_24_HOURS)
        for element_type, element_list in elements.items():
            for element in element_list:
                element_key = f"{scope}element:{element_type}:{element['name']}"
                element_data = {
                    "file_path": relative_path,
                    "root_path": root_path,
                    "line_number": element.get("line_number", 0),
                    "context": element.get("context", ""),
                }
                self.redis_client.lpush(element_key, json.dumps(element_data))
                self.redis_client.expire(element_key, TTL_24_HOURS)

    def _extract_element_code(self, content: str, line_number: int, element_type: str, max_lines: int = 50) -> str:
        """Extract code for a specific element with context.

        Issue #16173: moved to `npu_code_search_patterns.py`; this stays as a
        thin wrapper because it is pinned by test as an instance method.
        """
        return extract_element_code(content, line_number, element_type, max_lines)

    async def _store_single_element_embedding(
        self,
        element: Dict,
        element_type: str,
        content: str,
        file_path: str,
        language: str,
        embedding_generator: Any,
        source_id: str | None = None,
    ) -> bool:
        """Store the embedding of one code element (functions, classes); True once stored. Issue #620."""
        element_code = self._extract_element_code(content, element["line_number"], element_type)
        if not element_code.strip():
            return False

        content_hash = hashlib.sha256(element_code.encode()).hexdigest()
        result = await embedding_generator.generate_embedding(element_code, language)

        singular_type = element_type.rstrip("es") if element_type.endswith("es") else element_type
        doc_id = await self.npu_search_engine.store_code_embedding(
            embedding=result.embedding,
            code_content=element_code,
            file_path=file_path,
            line_number=element["line_number"],
            element_type=singular_type,
            element_name=element["name"],
            language=language,
            content_hash=content_hash,
            metadata={"source_id": source_id},
        )

        if doc_id:
            element["embedding_id"] = doc_id
            return True
        return False

    async def _generate_and_store_embeddings(
        self,
        content: str,
        file_path: str,
        language: str,
        elements: Dict[str, List[Dict]],
        source_id: str | None = None,
    ) -> int:
        """Generate and store embeddings for code elements. Issue #207, #620."""
        try:
            embedding_generator = await get_code_embedding_generator()
            await self._ensure_search_engine_initialized()

            return await self._store_element_embeddings(
                elements, content, file_path, language, embedding_generator, source_id
            )

        except Exception as e:
            self.logger.warning("Failed to generate embeddings for %s: %s", file_path, e)
            return 0

    async def _store_element_embeddings(
        self,
        elements: Dict[str, List[Dict]],
        content: str,
        file_path: str,
        language: str,
        embedding_generator: Any,
        source_id: str | None,
    ) -> int:
        """Store one embedding per function and class element; return how many were stored."""
        stored_count = 0
        for element_type in ["functions", "classes"]:
            for element in elements.get(element_type, []):
                if await self._store_single_element_embedding(
                    element, element_type, content, file_path, language, embedding_generator, source_id
                ):
                    stored_count += 1
        return stored_count

    async def _index_file(self, file_path: str, relative_path: str, root_path: str, source_id: str | None):
        """Index a single file with embeddings under its source's keys (Issue #207, #398, #20402)."""
        try:
            file_path = str(validate_path(file_path, allowed_roots=PROJECT_ALLOWED_ROOTS))
            async with aiofiles.open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                content = await f.read()

            if not content.strip():
                return

            file_ext = os.path.splitext(file_path)[1]
            language = language_name_for_extension(file_ext)
            elements = extract_code_elements(content, language, self.language_patterns)

            # the absolute path, the identity every other search returns: hybrid merges on (path, line) (#20402)
            embedding_count = await self._generate_and_store_embeddings(
                content, file_path, language, elements, source_id
            )

            if embedding_count > 0:
                self.logger.debug("Generated %d embeddings for %s", embedding_count, relative_path)

            index_data = self._build_file_index_data(relative_path, language, content, elements, root_path)

            await self._persist_file_index(index_data, relative_path, language, elements, root_path, source_id)

        except OSError as e:
            raise OSError(f"Failed to read file {file_path}: {e}")
        except Exception as e:
            raise Exception(f"Failed to index file {file_path}: {e}")

    async def _persist_file_index(
        self,
        index_data: Dict[str, Any],
        relative_path: str,
        language: str,
        elements: Dict[str, List],
        root_path: str,
        source_id: str | None,
    ) -> None:
        """Write one file's index entry under its source's keys (#20402)."""
        scope = self._scope(source_id)
        await asyncio.to_thread(
            self._store_file_to_redis,
            f"{scope}file:{relative_path}",
            f"{scope}lang:{language}",
            json.dumps(index_data),
            relative_path,
            elements,
            scope,
            root_path,
        )

    def _get_search_cache_key(
        self, query: str, search_type: str, language: str | None, source_id: str | None, reader: str = ""
    ) -> str:
        """Search cache key under the source's own prefix; JSON-encoded fields cannot run together (#398, #20402)."""
        cache_input = json.dumps([query, search_type, language, source_id, reader])
        digest = hashlib.md5(cache_input.encode(), usedforsecurity=False).hexdigest()
        return f"{self._source_cache_prefix(source_id)}{digest}"

    def _source_cache_prefix(self, source_id: str | None) -> str:
        """The cache-key prefix of ONE source; ``source_id`` is validated to hold no ``:`` (#20402)."""
        return f"{self.search_cache_prefix}{require_source_id(source_id, 'search cache')}:"

    def _merge_semantic_result(
        self,
        result: NpuCodeSearchResult,
        merged: Dict[tuple, NpuCodeSearchResult],
        semantic_weight: float,
    ) -> None:
        """Merge a semantic result into ``merged``, keyed by (file_path, line_number); score x weight. #620."""
        key = (result.file_path, result.line_number)
        weighted_score = result.confidence * semantic_weight
        merged[key] = NpuCodeSearchResult(
            file_path=result.file_path,
            content=result.content,
            line_number=result.line_number,
            confidence=weighted_score,
            context_lines=result.context_lines,
            metadata={
                **result.metadata,
                "search_type": "hybrid",
                "semantic_score": result.confidence,
            },
        )

    def _merge_keyword_result(
        self,
        result: NpuCodeSearchResult,
        merged: Dict[tuple, NpuCodeSearchResult],
        keyword_weight: float,
    ) -> None:
        """Merge a keyword result into ``merged``, keyed by (file_path, line_number); score x weight. #620."""
        key = (result.file_path, result.line_number)
        keyword_score = result.confidence * keyword_weight

        if key in merged:
            merged[key].confidence += keyword_score
            merged[key].metadata["keyword_score"] = result.confidence
            merged[key].metadata["combined"] = True
        else:
            merged[key] = NpuCodeSearchResult(
                file_path=result.file_path,
                content=result.content,
                line_number=result.line_number,
                confidence=keyword_score,
                context_lines=result.context_lines,
                metadata={
                    **result.metadata,
                    "search_type": "hybrid",
                    "keyword_score": result.confidence,
                },
            )

    def _rank_hybrid(
        self,
        semantic_results: List[NpuCodeSearchResult],
        keyword_results: List[NpuCodeSearchResult],
        semantic_weight: float,
        keyword_weight: float,
    ) -> List[NpuCodeSearchResult]:
        """Merge the semantic and keyword halves into one confidence-ranked list."""
        merged: Dict[tuple, NpuCodeSearchResult] = {}
        for result in semantic_results:
            self._merge_semantic_result(result, merged, semantic_weight)
        for result in keyword_results:
            self._merge_keyword_result(result, merged, keyword_weight)
        return sorted(merged.values(), key=lambda x: x.confidence, reverse=True)

    async def _search_hybrid(
        self,
        query: str,
        language: str | None,
        max_results: int,
        source_id: str | None = None,
        semantic_weight: float = 0.7,
    ) -> List[NpuCodeSearchResult]:
        """Combine semantic and keyword matches (``semantic_weight`` in 0-1), ranked. Issue #207, #620."""
        keyword_weight = 1.0 - semantic_weight
        semantic_results = []
        keyword_results = []

        try:
            semantic_results = await self._search_code_embeddings(query, language, max_results * 2, source_id)
        except EmbeddingUnavailableError:
            raise  # never keyword-only results in place of a refused semantic half (#18185)
        except Exception as e:
            self.logger.warning("Hybrid: semantic search failed: %s", e)

        try:
            keyword_results = await self._search_exact(query, language, max_results * 2, source_id)
        except Exception as e:
            self.logger.warning("Hybrid: keyword search failed: %s", e)

        results = self._rank_hybrid(semantic_results, keyword_results, semantic_weight, keyword_weight)
        self.logger.info(
            "Hybrid search: %d results (semantic: %d, keyword: %d)",
            len(results),
            len(semantic_results),
            len(keyword_results),
        )
        return results[:max_results]

    async def _execute_search_by_type(
        self,
        query: str,
        search_type: str,
        language: str | None,
        max_results: int,
        source_id: str | None = None,
        principal: KbPrincipal = SYSTEM_SCOPE,
    ) -> List[NpuCodeSearchResult]:
        """Execute search based on type (Issue #207, #398: extracted)."""
        if search_type == "element":
            return await self._search_elements(query, language, max_results, source_id)
        elif search_type == "exact":
            return await self._search_exact(query, language, max_results, source_id)
        elif search_type == "regex":
            return await self._search_regex(query, language, max_results, source_id)
        elif search_type == "hybrid":
            return await self._search_hybrid(query, language, max_results, source_id)
        return await self._search_semantic(query, language, max_results, source_id, principal)

    async def _cached_results(self, cache_key: str | None, start_time: float) -> List[NpuCodeSearchResult] | None:
        """Results cached under ``cache_key``, recording the hit in stats; None on a miss or with no key."""
        cached_result = cache_key and await asyncio.to_thread(self.redis_client.get, cache_key)
        if not cached_result:
            return None
        self.stats.redis_cache_hit = True
        results = [NpuCodeSearchResult(**r) for r in json.loads(cached_result)]
        self.stats.search_time_ms = (time.time() - start_time) * 1000
        self.stats.results_count = len(results)
        return results

    async def _cache_and_record(self, cache_key: str | None, results: list, start_time: float) -> None:
        """Cache a search's results and record its stats (#3290: keep the npu_acceleration_used the search set)."""
        if cache_key:
            payload = json.dumps(serialize_results(results))
            await asyncio.to_thread(self.redis_client.setex, cache_key, self.cache_ttl, payload)
        self.stats.search_time_ms = (time.time() - start_time) * 1000
        self.stats.redis_cache_hit = False
        self.stats.results_count = len(results)

    async def search_code(
        self,
        query: str,
        search_type: str = "semantic",
        language: str | None = None,
        max_results: int = 20,
        *,
        source_id: str | None = None,
        principal: KbPrincipal = SYSTEM_SCOPE,
    ) -> List[NpuCodeSearchResult]:
        """Search ONE source's indexed code; no source, no search (Issue #398, #20402)."""
        self._scope(source_id)  # outside the try below: a refusal must not read as "no matches"
        start_time = time.time()

        try:
            principal, reader = await cache_reader(search_type, principal)
            args = (query, search_type, language, source_id, reader)
            cache_key = None if reader is None else self._get_search_cache_key(*args)
            cached = await self._cached_results(cache_key, start_time)
            if cached is not None:
                return cached[:max_results]

            results = await self._execute_search_by_type(
                query, search_type, language, max_results, source_id, principal
            )
            await self._cache_and_record(cache_key, results, start_time)
            self._npu_by_source[source_id] = self.stats.npu_acceleration_used
            return results

        except EmbeddingUnavailableError:
            raise  # a refused query space is a failed search, never "no matches" (#18185)
        except Exception as e:
            self.logger.error("Code search failed: %s", e)
            return []

    async def _search_elements(
        self, query: str, language: str | None, max_results: int, source_id: str | None = None
    ) -> List[NpuCodeSearchResult]:
        """Search for specific code elements (functions, classes, etc.)"""
        results = []

        # Search across all element types - Issue #380: Use module-level tuple
        for element_type in _CODE_ELEMENT_TYPES:
            element_key = f"{self._scope(source_id)}element:{element_type}:{query}"
            # Issue #361 - avoid blocking
            element_data_list = await asyncio.to_thread(self.redis_client.lrange, element_key, 0, max_results)

            for element_data in element_data_list:
                try:
                    result = await self._element_result(json.loads(element_data), element_type, query, language)
                    if result is not None:
                        results.append(result)
                except Exception as e:
                    self.logger.error("Error processing element result: %s", e)

        return results[:max_results]

    async def _element_result(
        self, element: Dict[str, Any], element_type: str, query: str, language: str | None
    ) -> NpuCodeSearchResult | None:
        """Build the exact-match result for one indexed element; None if the language filter excludes it."""
        file_path = os.path.join(element.get("root_path", ""), element["file_path"])
        if language and not self._file_matches_language(file_path, language):
            return None
        root_path = element.get("root_path") or ""
        content_lines = await self._get_file_context(file_path, element["line_number"], root_path=root_path)
        return NpuCodeSearchResult(
            file_path=file_path,
            content=element.get("context", ""),
            line_number=element["line_number"],
            confidence=1.0,  # Exact match
            context_lines=content_lines,
            metadata={"element_type": element_type, "search_type": "element", "query": query},
        )

    def _search_lines_for_query(
        self, lines: List[str], query: str, file_path: str, language: str
    ) -> List[NpuCodeSearchResult]:
        """Search lines for exact query match (Issue #334 - extracted helper)."""
        results = []
        for i, line in enumerate(lines):
            if query not in line:
                continue
            context_lines = self._get_context_lines(lines, i, 2)
            result = NpuCodeSearchResult(
                file_path=file_path,
                content=line.strip(),
                line_number=i + 1,
                confidence=1.0,
                context_lines=context_lines,
                metadata={"search_type": "exact", "query": query, "language": language},
            )
            results.append(result)
        return results

    async def _search_file_exact(
        self, file_data: Dict[str, Any], query: str, language: str | None
    ) -> List[NpuCodeSearchResult]:
        """Search single file for exact matches (Issue #334 - extracted helper)."""
        file_path = os.path.join(file_data.get("root_path", ""), file_data["file_path"])
        file_language = file_data["language"]

        if language and file_language != language:
            return []

        try:
            file_path, content = await self._read_indexed(file_path, file_data.get("root_path") or "")
            lines = content.splitlines()
            return self._search_lines_for_query(lines, query, file_path, file_language)
        except Exception as e:
            self.logger.error("Error processing file %s: %s", file_path, e)
        return []

    async def _search_exact(
        self, query: str, language: str | None, max_results: int, source_id: str | None = None
    ) -> List[NpuCodeSearchResult]:
        """Perform exact string search"""
        results = []
        pattern = f"{self._scope(source_id)}file:*"
        # Issue #361 - avoid blocking
        file_keys = await asyncio.to_thread(self.redis_client.keys, pattern)

        for file_key in file_keys:
            try:
                # Issue #361 - avoid blocking
                file_data_raw = await asyncio.to_thread(self.redis_client.get, file_key)
                file_data = json.loads(file_data_raw)
                file_results = await self._search_file_exact(file_data, query, language)
                results.extend(file_results)
                if len(results) >= max_results:
                    return results[:max_results]
            except Exception as e:
                self.logger.error("Error processing file key %s: %s", file_key, e)

        return results

    def _search_lines_regex(
        self, lines: List[str], pattern, query: str, file_path: str, language: str
    ) -> List[NpuCodeSearchResult]:
        """Search lines with regex pattern (Issue #334 - extracted helper)."""
        results = []
        for i, line in enumerate(lines):
            matches = list(pattern.finditer(line))
            if not matches:
                continue
            context_lines = self._get_context_lines(lines, i, 2)
            # Create one result per match
            for match in matches:
                result = NpuCodeSearchResult(
                    file_path=file_path,
                    content=line.strip(),
                    line_number=i + 1,
                    confidence=0.9,
                    context_lines=context_lines,
                    metadata={
                        "search_type": "regex",
                        "query": query,
                        "match": match.group(),
                        "language": language,
                    },
                )
                results.append(result)
        return results

    async def _search_file_regex(
        self, file_data: Dict[str, Any], pattern, query: str, language: str | None
    ) -> List[NpuCodeSearchResult]:
        """Search single file with regex (Issue #334 - extracted helper)."""
        file_path = os.path.join(file_data.get("root_path", ""), file_data["file_path"])
        file_language = file_data["language"]

        if language and file_language != language:
            return []

        try:
            file_path, content = await self._read_indexed(file_path, file_data.get("root_path") or "")
            lines = content.splitlines()
            return self._search_lines_regex(lines, pattern, query, file_path, file_language)
        except Exception as e:
            self.logger.error("Error processing file %s: %s", file_path, e)
        return []

    async def _search_regex(
        self, query: str, language: str | None, max_results: int, source_id: str | None = None
    ) -> List[NpuCodeSearchResult]:
        """Perform regex search"""
        import re

        try:
            safe_query = re.escape(query)
            pattern = re.compile(safe_query, re.IGNORECASE | re.MULTILINE)
        except re.error as e:
            self.logger.error("Invalid regex pattern: %s, error: %s", query, e)
            return []

        results = []
        file_keys = await asyncio.to_thread(self.redis_client.keys, f"{self._scope(source_id)}file:*")  # #361

        for file_key in file_keys:
            try:
                file_data_raw = await asyncio.to_thread(self.redis_client.get, file_key)
                file_data = json.loads(file_data_raw)
                file_results = await self._search_file_regex(file_data, pattern, query, language)
                results.extend(file_results)
                if len(results) >= max_results:
                    return results[:max_results]
            except Exception as e:
                self.logger.error("Error processing file key %s: %s", file_key, e)

        return results

    def _calculate_semantic_match(self, line: str, query_words: List[str]) -> tuple | None:
        """Calculate semantic match score for a line (Issue #334 - extracted helper)."""
        line_lower = line.lower()
        matches = sum(1 for word in query_words if word in line_lower)
        if matches == 0:
            return None
        confidence = matches / len(query_words)
        if confidence < 0.3:
            return None
        return (matches, confidence)

    def _search_lines_semantic(
        self,
        lines: List[str],
        query: str,
        query_words: List[str],
        file_path: str,
        language: str,
    ) -> List[NpuCodeSearchResult]:
        """Search lines with semantic matching (Issue #334 - extracted helper)."""
        results = []
        for i, line in enumerate(lines):
            match_info = self._calculate_semantic_match(line, query_words)
            if not match_info:
                continue
            matches, confidence = match_info
            context_lines = self._get_context_lines(lines, i, 2)
            result = NpuCodeSearchResult(
                file_path=file_path,
                content=line.strip(),
                line_number=i + 1,
                confidence=confidence,
                context_lines=context_lines,
                metadata={
                    "search_type": "semantic",
                    "query": query,
                    "matches": matches,
                    "language": language,
                },
            )
            results.append(result)
        return results

    async def _search_file_semantic(
        self,
        file_data: Dict[str, Any],
        query: str,
        query_words: List[str],
        language: str | None,
    ) -> List[NpuCodeSearchResult]:
        """Search single file semantically (Issue #334 - extracted helper)."""
        file_path = os.path.join(file_data.get("root_path", ""), file_data["file_path"])
        file_language = file_data["language"]

        if language and file_language != language:
            return []

        try:
            file_path, content = await self._read_indexed(file_path, file_data.get("root_path") or "")
            lines = content.splitlines()
            return self._search_lines_semantic(lines, query, query_words, file_path, file_language)
        except Exception as e:
            self.logger.error("Error processing file %s: %s", file_path, e)
        return []

    async def _convert_npu_result(self, result: Any) -> NpuCodeSearchResult:
        """Convert NPU search result to NpuCodeSearchResult (Issue #398: extracted)."""
        file_path = result.metadata.get("file_path", "unknown")
        line_number = result.metadata.get("line_number", 0)
        context_lines = await self._get_file_context(file_path, line_number, context_size=3)
        return NpuCodeSearchResult(
            file_path=file_path,
            content=result.content,
            line_number=line_number,
            confidence=result.score,
            context_lines=context_lines,
            metadata={
                **result.metadata,
                "device_used": result.device_used,
                "processing_time_ms": result.processing_time_ms,
                "embedding_model": result.embedding_model,
            },
        )

    async def _run_npu_semantic_search(
        self, query: str, language: str | None, max_results: int, source_id: str, principal: KbPrincipal = SYSTEM_SCOPE
    ) -> List[NpuCodeSearchResult]:
        """Run NPU-accelerated semantic search over ONE source's documents (Issue #398, #20402)."""
        await self._ensure_search_engine_initialized()
        search_results, metrics = await self.npu_search_engine.search(
            query=query,
            similarity_top_k=max_results,
            filters=source_kb_filters(language, source_id),
            enable_npu_acceleration=self.npu_available,
            principal=principal,  # only what this reader may read (#16654)
        )
        raise_if_embedding_refused(metrics)  # an outage is not "no matches" (#18185)
        code_results = [await self._convert_npu_result(r) for r in search_results]
        self.stats = SearchStats(
            total_files_indexed=len(code_results),
            search_time_ms=metrics.total_search_time_ms,
            npu_acceleration_used=(metrics.device_used not in ("cpu_fallback", "knowledge_base")),
            redis_cache_hit=False,
            results_count=len(code_results),
        )
        self.logger.info(
            "✅ Semantic search: %d results in %.2fms using %s",
            len(code_results),
            metrics.total_search_time_ms,
            metrics.device_used,
        )
        return code_results

    async def _convert_embedding_search_result(
        self, sr: Dict[str, Any], query: str, device_used: str
    ) -> NpuCodeSearchResult:
        """Convert a single embedding search result dict to NpuCodeSearchResult. Issue #620."""
        metadata = sr["metadata"]
        file_path = metadata.get("file_path", "unknown")
        line_number = metadata.get("line_number", 0)
        context_lines = await self._get_file_context(file_path, line_number)

        return NpuCodeSearchResult(
            file_path=file_path,
            content=sr["content"][:500],
            line_number=line_number,
            confidence=sr["score"],
            context_lines=context_lines,
            metadata={
                "element_type": metadata.get("element_type"),
                "element_name": metadata.get("element_name"),
                "language": metadata.get("language"),
                "search_type": "semantic_embedding",
                "device_used": device_used,
                "query": query,
            },
        )

    def _update_embedding_search_stats(
        self, results: List[NpuCodeSearchResult], search_time: float, query_result: Any
    ) -> None:
        """Update search statistics after embedding search (``search_time`` in ms). Issue #620."""
        self.stats = SearchStats(
            total_files_indexed=len(results),
            search_time_ms=search_time,
            npu_acceleration_used=(query_result.device_used in ["npu", "gpu"]),
            redis_cache_hit=query_result.cache_hit,
            results_count=len(results),
        )

    async def _search_code_embeddings(
        self, query: str, language: str | None, max_results: int, source_id: str | None = None
    ) -> List[NpuCodeSearchResult]:
        """Search the code index with a CodeBERT query, the model that built it. Issue #207, #620, #18185."""
        start_time = time.time()

        try:
            query_result = await self._embed_code_query(query, language)
            await self._ensure_search_engine_initialized()

            search_results = await self.npu_search_engine.search_code_embeddings(
                query_embedding=query_result.embedding,
                language=language,
                max_results=max_results,
                similarity_threshold=0.4,
                source_id=source_id,
            )
            results = [
                await self._convert_embedding_search_result(sr, query, query_result.device_used)
                for sr in search_results
            ]
            search_time = (time.time() - start_time) * 1000
            self._update_embedding_search_stats(results, search_time, query_result)
            self.logger.info(
                "Code embedding search: %d results in %.2fms using %s",
                len(results),
                search_time,
                query_result.device_used,
            )
            return results

        except Exception as e:
            self.logger.error("Code embedding search failed: %s", e)
            raise

    async def _embed_code_query(self, query: str, language: str | None) -> Any:
        """Embed ``query`` with the code index's model, or refuse: never another model's vector (#18185)."""
        try:
            embedding_generator = await get_code_embedding_generator()
            return await embedding_generator.generate_embedding(query, language or "python")
        except Exception as exc:
            raise EmbeddingUnavailableError(f"code index model unavailable ({type(exc).__name__}); refused") from exc

    async def _fallback_word_matching(
        self, query: str, language: str | None, max_results: int, source_id: str | None = None
    ) -> List[NpuCodeSearchResult]:
        """Fallback word-matching when embedding search unavailable.
        Issue #207: Deprecated fallback, prefer semantic search.
        Issue #3290: Marks npu_acceleration_used=False so stats accurately
        reflect that the NPU was NOT used for this query.
        """
        results = []
        query_words = query.lower().split()
        pattern = f"{self._scope(source_id)}file:*"
        file_keys = await asyncio.to_thread(self.redis_client.keys, pattern)

        for file_key in file_keys:
            try:
                file_data_raw = await asyncio.to_thread(self.redis_client.get, file_key)
                file_data = json.loads(file_data_raw)
                file_results = await self._search_file_semantic(file_data, query, query_words, language)
                results.extend(file_results)
            except Exception as file_error:
                self.logger.error("Error processing file key %s: %s", file_key, file_error)

        results.sort(key=lambda x: x.confidence, reverse=True)
        # Issue #3290: word-matching never uses NPU — record this accurately
        self.stats.npu_acceleration_used = False
        return results[:max_results]

    async def _search_semantic(
        self, query: str, language: str | None, max_results: int, source_id: str | None = None, principal=SYSTEM_SCOPE
    ) -> List[NpuCodeSearchResult]:
        """Semantic search using code embeddings. Issue #207. Tries:
        1. Code embedding search (ChromaDB + CodeBERT)
        2. General NPU semantic search (knowledge base)
        3. Word-matching fallback (deprecated)
        """
        try:
            return await self._search_code_embeddings(query, language, max_results, source_id)
        except EmbeddingUnavailableError:
            raise  # a refusal reaches the caller; it is not degraded to another tier (#18185)
        except Exception as e:
            self.logger.warning("Code embedding search failed: %s, trying NPU search", e)

        try:
            found = await self._run_npu_semantic_search(query, language, max_results, source_id, principal)
            if found:
                return found
        except EmbeddingUnavailableError:
            raise
        except Exception as e:
            self.logger.warning("NPU semantic search failed: %s, using word matching", e)

        return await self._fallback_word_matching(query, language, max_results, source_id)

    def _file_matches_language(self, file_path: str, language: str) -> bool:
        """Check if file matches the specified language"""
        file_ext = os.path.splitext(file_path)[1]
        detected_language = language_name_for_extension(file_ext)
        return detected_language == language

    async def _read_indexed(self, file_path: str, root_path: str | None) -> tuple[str, str]:
        """Read the file an index entry names, if it still opens within *root_path* (#12358); else ``ValueError``."""
        if not opens_within(file_path, root_path):
            raise ValueError("The file no longer opens as it was indexed")
        file_path = str(validate_path(file_path, allowed_roots=PROJECT_ALLOWED_ROOTS))
        async with aiofiles.open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            return file_path, await f.read()

    async def _get_file_context(
        self, file_path: str, line_number: int, context_size: int = 3, root_path: str | None = None
    ) -> List[str]:
        """Get context lines around a specific line number"""
        try:
            _, content = await self._read_indexed(file_path, root_path)
            lines = content.splitlines(keepends=True)
            return self._get_context_lines(lines, line_number - 1, context_size)

        except OSError as e:
            self.logger.error("Failed to read file %s: %s", file_path, e)
            return []
        except Exception as e:
            self.logger.error(f"Error getting context for {file_path}:{line_number}: {e}")
            return []

    def _get_context_lines(self, lines: List[str], center_index: int, context_size: int) -> List[str]:
        """Get context lines around a center index"""
        start = max(0, center_index - context_size)
        end = min(len(lines), center_index + context_size + 1)

        context = []
        for i in range(start, end):
            prefix = ">>> " if i == center_index else "    "
            context.append(f"{prefix}{i + 1}: {lines[i].rstrip()}")

        return context

    def get_search_stats(self) -> SearchStats:
        """Get current search statistics"""
        return self.stats

    async def clear_cache(self) -> Dict[str, Any]:
        """Clear search cache"""
        try:
            pattern = f"{self.search_cache_prefix}*"

            # Issue #361 - avoid blocking
            def _clear_cache():
                keys = self.redis_client.keys(pattern)
                if keys:
                    return self.redis_client.delete(*keys)
                return 0

            deleted = await asyncio.to_thread(_clear_cache)
            return {"status": "success", "keys_deleted": deleted}
        except Exception as e:
            logger.error("Failed to clear cache: %s", e)
            return {"status": "error", "error": "Cache clear failed"}

    async def get_index_status(self, source_id: str) -> Dict[str, Any]:
        """Get ONE source's indexing status; no cross-source aggregate exists (#20402)."""
        scope = self._scope(source_id)
        try:
            await self._ensure_redis()
            prefix = self._source_cache_prefix(source_id)
            file_count, language_stats, cache_count = await fetch_index_status(self.redis_async_client, scope, prefix)

            return {
                "total_files_indexed": file_count,
                "languages": language_stats,
                "npu_available": self.npu_available,
                "cache_keys": cache_count,
                # Issue #3290: surface NPU utilisation so it can be monitored
                "npu_acceleration_used": self._npu_by_source.get(source_id, False),
                "last_search_device": ("npu" if self._npu_by_source.get(source_id) else "cpu"),
            }

        except Exception as e:
            logger.error("Failed to get index status: %s", e)
            return {"status": "error", "error": "Failed to retrieve index status"}


get_npu_code_search = lazy_singleton(NPUCodeSearchAgent)


async def search_codebase(
    query: str,
    search_type: str = "semantic",
    language: str | None = None,
    max_results: int = 20,
    *,
    source_id: str | None = None,
    principal: KbPrincipal = SYSTEM_SCOPE,
) -> List[NpuCodeSearchResult]:
    """Search ONE source's index: ``search_type`` is semantic/exact/regex/element/hybrid (#20402)."""
    agent = get_npu_code_search()
    return await agent.search_code(query, search_type, language, max_results, source_id=source_id, principal=principal)


async def index_project(root_path: str, force_reindex: bool = False, *, source_id: str | None = None) -> Dict[str, Any]:
    """Index ``root_path`` under ``source_id``'s keys; ``force_reindex`` rebuilds it (#20402)."""
    return await get_npu_code_search().index_codebase(root_path, force_reindex, source_id=source_id)
