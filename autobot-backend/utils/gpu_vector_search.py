# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
GPU-Accelerated Vector Search - Hybrid FAISS-GPU + ChromaDB Architecture

Provides high-performance similarity search by combining:
- FAISS-GPU: GPU-accelerated similarity computation (10-100x speedup)
- ChromaDB: Document storage, metadata management, persistence

This hybrid approach gives best of both worlds:
- Fast GPU similarity search for large vector collections
- Rich metadata filtering and document retrieval from ChromaDB
- Automatic fallback to CPU when GPU unavailable

Issue #387: GPU-Accelerated Vector Search Implementation
"""

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

from autobot_shared.logging_manager import get_logger
from knowledge.backends import BaseClient, BaseCollection
from knowledge.backends.where_filter import matches_where
from knowledge.hnsw_prefetch import attach_prefetcher
from llm_shared.torch_loader import LazyAttr, modules_available
from utils.async_initializable import AsyncInitializable

# FAISS and ChromaDB are imported as whole-module objects (faiss.IndexFlatL2(),
# faiss.StandardGpuResources(), etc.) so optional_import() — which extracts
# individual symbols — cannot replace these blocks without refactoring all
# 15+ call sites.  MissingDep is applied at the module level below instead.
# faiss and chromadb resolve on first use through the shared loader: a failed first import is recorded once
# and never re-run by a second importer (#22946). Availability is a find_spec answer, not an import.
faiss = LazyAttr("faiss")
chromadb = LazyAttr("chromadb")
FAISS_AVAILABLE = modules_available("faiss")
CHROMADB_AVAILABLE = modules_available("chromadb")


def faiss_gpu_available() -> bool:
    """True when the installed faiss build exposes ``StandardGpuResources`` (imports faiss on first call)."""
    if not FAISS_AVAILABLE:
        return False
    try:
        return hasattr(faiss._resolve(), "StandardGpuResources")
    except ImportError:
        return False


logger = get_logger(__name__)


class IndexType(Enum):
    """FAISS index types with different performance characteristics."""

    FLAT_L2 = "flat_l2"  # Exact search, O(n) but fast on GPU
    FLAT_IP = "flat_ip"  # Inner product (cosine with normalized vectors)
    IVF_FLAT = "ivf_flat"  # Inverted file index, faster for large datasets
    IVF_PQ = "ivf_pq"  # Product quantization, memory efficient
    HNSW = "hnsw"  # Hierarchical NSW, good recall/speed tradeoff
    SQ8 = "sq8"  # Issue #8155: Scalar Quantization 8-bit — 4× memory reduction, <1% recall loss


class SearchBackend(Enum):
    """Available search backends."""

    FAISS_GPU = "faiss_gpu"
    FAISS_CPU = "faiss_cpu"
    CHROMADB = "chromadb"


@dataclass
class VectorSearchConfig:
    """Configuration for GPU vector search."""

    # Index settings
    index_type: IndexType = IndexType.FLAT_IP
    embedding_dim: int = 384  # sentence-transformers default
    use_gpu: bool = True
    gpu_device: int = 0

    # IVF settings (if using IVF index types)
    nlist: int = 100  # Number of clusters for IVF
    nprobe: int = 10  # Number of clusters to search

    # Performance settings
    batch_size: int = 1000
    max_vectors_in_memory: int = 1_000_000

    # IVFPQ settings (for collections > 100K vectors)
    ivfpq_m_pq: int = 96  # sub-vectors for PQ (dim/8)
    ivfpq_nbits: int = 8  # bits per sub-code
    ivfpq_nprobe: int = 64  # cells to probe at search time
    ivfpq_index_dir: str = "/tmp/autobot_faiss_indexes"  # nosec B108  # test/controlled code uses tmpdir intentionally
    ivfpq_min_vectors: int = 100_000  # threshold to activate IVFPQ

    # Persistence
    index_path: str | None = None
    auto_save: bool = True
    save_interval_seconds: int = 300


@dataclass
class GpuSearchResult:
    """Individual search result."""

    doc_id: str
    score: float
    distance: float
    metadata: Dict[str, Any] = field(default_factory=dict)
    content: str | None = None


@dataclass
class GpuSearchMetrics:
    """Performance metrics for search operation."""

    query_time_ms: float
    total_vectors_searched: int
    results_returned: int
    backend_used: SearchBackend
    gpu_utilized: bool
    index_type: str


class GPUVectorIndex:
    """
    GPU-accelerated FAISS index wrapper.

    Provides fast similarity search on GPU with automatic fallback to CPU.
    Designed to work alongside ChromaDB for document storage.
    """

    def __init__(self, config: VectorSearchConfig):
        """Initialize GPU vector index."""
        self.config = config
        self.index: Any | None = None
        self.gpu_resources: Any | None = None
        self.id_map: Dict[int, str] = {}  # FAISS internal ID → document ID
        self.reverse_id_map: Dict[str, int] = {}  # document ID → FAISS internal ID
        self.next_id: int = 0
        self.is_trained: bool = False
        self._lock = asyncio.Lock()
        self._hnsw_prefetcher: Any | None = None  # Issue #8161: HNSW prefetch

        # Backend tracking
        self.backend = SearchBackend.CHROMADB  # Default fallback
        self.last_save_time: datetime | None = None

    async def initialize(self) -> bool:
        """Initialize the FAISS index with GPU support if available."""
        if not FAISS_AVAILABLE:
            logger.warning("FAISS not available. Install with: pip install faiss-gpu")
            return False

        try:
            async with self._lock:
                # Check for WSL environment - GPU operations can hang in WSL
                is_wsl = self._detect_wsl()
                use_gpu = self.config.use_gpu and faiss_gpu_available() and not is_wsl

                if is_wsl and self.config.use_gpu:
                    logger.info("WSL environment detected - using CPU mode " "(GPU operations may hang in WSL)")
                elif self.config.use_gpu and not faiss_gpu_available() and not is_wsl:
                    # #15163: distinguish "no GPU present" (use_gpu was never
                    # set, or _initialize_gpu_index below fails and says so)
                    # from this case -- GPU requested, but the installed
                    # faiss build has no faiss.StandardGpuResources at all,
                    # so the attempt below was never going to happen.
                    logger.warning(
                        "GPU vector search requested but faiss-gpu is not installed "
                        "(only faiss-cpu) — falling back to CPU. Install requirements-gpu-faiss.txt "
                        "on a GPU host to enable it (#15163)."
                    )

                # Try GPU initialization first (skip in WSL)
                if use_gpu:
                    success = await self._initialize_gpu_index()
                    if success:
                        self.backend = SearchBackend.FAISS_GPU
                        logger.info(f"✅ GPU Vector Index initialized on device {self.config.gpu_device}")
                        return True

                # Fall back to CPU
                success = await self._initialize_cpu_index()
                if success:
                    self.backend = SearchBackend.FAISS_CPU
                    logger.info("✅ CPU Vector Index initialized (GPU fallback)")
                    return True

                return False

        except Exception as e:
            logger.error("Failed to initialize vector index: %s", e)
            return False

    def _detect_wsl(self) -> bool:
        """Detect if running in Windows Subsystem for Linux."""
        try:
            with open("/proc/version", "r", encoding="utf-8") as f:
                return "microsoft" in f.read().lower()
        except Exception:
            return False

    async def _initialize_gpu_index(self) -> bool:
        """Initialize FAISS index on GPU."""
        try:
            # Create GPU resources
            self.gpu_resources = faiss.StandardGpuResources()

            # Create base CPU index first
            cpu_index = self._create_base_index()

            # Transfer to GPU
            self.index = faiss.index_cpu_to_gpu(self.gpu_resources, self.config.gpu_device, cpu_index)

            logger.info(
                f"✅ FAISS GPU index created: {self.config.index_type.value}, " f"dim={self.config.embedding_dim}"
            )
            return True

        except Exception as e:
            logger.warning("GPU index initialization failed: %s", e)
            return False

    async def _initialize_cpu_index(self) -> bool:
        """Initialize FAISS index on CPU."""
        try:
            self.index = self._create_base_index()
            logger.info(
                f"✅ FAISS CPU index created: {self.config.index_type.value}, " f"dim={self.config.embedding_dim}"
            )
            return True
        except Exception as e:
            logger.error("CPU index initialization failed: %s", e)
            return False

    def _create_base_index(self) -> Any:
        """Create base FAISS index based on configuration."""
        dim = self.config.embedding_dim

        if self.config.index_type == IndexType.FLAT_L2:
            return faiss.IndexFlatL2(dim)

        elif self.config.index_type == IndexType.FLAT_IP:
            return faiss.IndexFlatIP(dim)

        elif self.config.index_type == IndexType.IVF_FLAT:
            quantizer = faiss.IndexFlatIP(dim)
            index = faiss.IndexIVFFlat(quantizer, dim, self.config.nlist)
            return index

        elif self.config.index_type == IndexType.IVF_PQ:
            quantizer = faiss.IndexFlatIP(dim)
            index = faiss.IndexIVFPQ(
                quantizer,
                dim,
                self.config.nlist,
                self.config.ivfpq_m_pq,
                self.config.ivfpq_nbits,
            )
            return index

        elif self.config.index_type == IndexType.HNSW:
            index = faiss.IndexHNSWFlat(dim, 32)  # 32 neighbors
            index.hnsw.efConstruction = 200
            index.hnsw.efSearch = 64
            # Issue #8161: attach prefetcher after index creation
            self._hnsw_prefetcher = attach_prefetcher(index)
            return index

        elif self.config.index_type == IndexType.SQ8:
            # Issue #8155: Scalar Quantization 8-bit — 4× memory reduction vs float32.
            # Uses inner-product metric (cosine after L2-norm) matching FLAT_IP behaviour.
            return faiss.IndexScalarQuantizer(dim, faiss.ScalarQuantizer.QT_8bit, faiss.METRIC_INNER_PRODUCT)

        else:
            # Default to flat IP
            return faiss.IndexFlatIP(dim)

    def _prepare_embeddings(self, embeddings: np.ndarray, normalize: bool) -> np.ndarray:
        """
        Prepare embeddings for indexing by ensuring correct dtype and normalizing.

        Issue #620.

        Args:
            embeddings: Raw embedding array
            normalize: Whether to L2-normalize for cosine similarity

        Returns:
            Prepared embeddings array
        """
        embeddings = np.ascontiguousarray(embeddings.astype(np.float32))

        if normalize:
            norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
            norms[norms == 0] = 1  # Avoid division by zero
            embeddings = embeddings / norms

        return embeddings

    async def _train_index_if_needed(self, embeddings: np.ndarray) -> None:
        """
        Train the index if it requires training (e.g., IVF indices).

        Issue #620.

        Args:
            embeddings: Training data
        """
        if self.is_trained or not hasattr(self.index, "train"):
            return

        if self.index.is_trained:
            self.is_trained = True
            return

        if len(embeddings) >= self.config.nlist:
            await asyncio.to_thread(self.index.train, embeddings)
            self.is_trained = True
        else:
            logger.warning(
                f"Not enough vectors to train IVF index " f"(need {self.config.nlist}, have {len(embeddings)})"
            )

    def _update_id_mappings(self, doc_ids: List[str]) -> None:
        """
        Update internal ID mappings for new documents.

        Issue #620.

        Args:
            doc_ids: List of document IDs to map
        """
        for doc_id in doc_ids:
            internal_id = self.next_id
            self.id_map[internal_id] = doc_id
            self.reverse_id_map[doc_id] = internal_id
            self.next_id += 1

    async def add_vectors(
        self,
        embeddings: np.ndarray,
        doc_ids: List[str],
        normalize: bool = True,
    ) -> int:
        """
        Add vectors to the index.

        Issue #620: Refactored to use helper methods.

        Args:
            embeddings: Numpy array of shape (n, dim)
            doc_ids: List of document IDs corresponding to embeddings
            normalize: Whether to L2-normalize vectors (recommended for cosine similarity)

        Returns:
            Number of vectors added
        """
        if self.index is None:
            raise RuntimeError("Index not initialized. Call initialize() first.")

        if len(embeddings) != len(doc_ids):
            raise ValueError("Number of embeddings must match number of doc_ids")

        async with self._lock:
            embeddings = self._prepare_embeddings(embeddings, normalize)
            await self._train_index_if_needed(embeddings)
            await asyncio.to_thread(self.index.add, embeddings)
            self._update_id_mappings(doc_ids)

            if self.config.auto_save and self.config.index_path:
                await self._maybe_save()

            return len(embeddings)

    def _prepare_query_vector(self, query_embedding: np.ndarray, normalize: bool) -> np.ndarray:
        """
        Prepare query vector for FAISS search.

        Issue #620: Extracted from search to reduce function length.

        Args:
            query_embedding: Raw query vector
            normalize: Whether to L2 normalize

        Returns:
            Prepared query array of shape (1, dim)
        """
        query = np.ascontiguousarray(query_embedding.astype(np.float32))
        if query.ndim == 1:
            query = query.reshape(1, -1)

        if normalize:
            norm = np.linalg.norm(query)
            if norm > 0:
                query = query / norm

        return query

    def _convert_search_results(self, distances: np.ndarray, indices: np.ndarray) -> List["GpuSearchResult"]:
        """
        Convert FAISS search output to GpuSearchResult objects.

        Issue #620: Extracted from search to reduce function length.

        Args:
            distances: Distance array from FAISS
            indices: Index array from FAISS

        Returns:
            List of GpuSearchResult objects
        """
        results = []
        for dist, idx in zip(distances[0], indices[0]):
            if idx == -1:  # FAISS returns -1 for missing results
                continue

            doc_id = self.id_map.get(idx, f"unknown_{idx}")

            # Convert distance to similarity score
            # For IP (inner product), higher is better
            # For L2, lower is better - convert to similarity
            if self.config.index_type in (IndexType.FLAT_IP, IndexType.IVF_FLAT, IndexType.SQ8):
                score = float(dist)  # Already similarity
            else:
                score = 1.0 / (1.0 + float(dist))  # Convert L2 distance to similarity

            results.append(
                GpuSearchResult(
                    doc_id=doc_id,
                    score=score,
                    distance=float(dist),
                )
            )

        return results

    async def search(
        self,
        query_embedding: np.ndarray,
        top_k: int = 10,
        normalize: bool = True,
    ) -> Tuple[List[GpuSearchResult], GpuSearchMetrics]:
        """
        Search for similar vectors.

        Issue #620: Refactored to use extracted helper methods.

        Args:
            query_embedding: Query vector of shape (dim,) or (1, dim)
            top_k: Number of results to return
            normalize: Whether to normalize query vector

        Returns:
            Tuple of (search results, performance metrics)
        """
        if self.index is None:
            raise RuntimeError("Index not initialized. Call initialize() first.")

        start_time = time.perf_counter()

        # Issue #620: Use helper for query preparation
        query = self._prepare_query_vector(query_embedding, normalize)

        # Set search parameters for IVF indices
        if hasattr(self.index, "nprobe"):
            self.index.nprobe = self.config.nprobe

        # Issue #8161: warm HNSW entry-point neighbor lists before traversal
        if self._hnsw_prefetcher is not None:
            self._hnsw_prefetcher.warmup_entry_point()

        # Execute search
        distances, indices = await asyncio.to_thread(self.index.search, query, top_k)

        # Issue #8161: speculatively prefetch level-0 neighbors of top results
        if self._hnsw_prefetcher is not None:
            valid_ids = [int(i) for i in indices[0] if i >= 0]
            self._hnsw_prefetcher.speculative_prefetch(valid_ids)

        # Issue #620: Use helper for result conversion
        results = self._convert_search_results(distances, indices)

        query_time = (time.perf_counter() - start_time) * 1000

        metrics = GpuSearchMetrics(
            query_time_ms=query_time,
            total_vectors_searched=self.index.ntotal if self.index else 0,
            results_returned=len(results),
            backend_used=self.backend,
            gpu_utilized=self.backend == SearchBackend.FAISS_GPU,
            index_type=self.config.index_type.value,
        )

        return results, metrics

    def _prepare_batch_queries(self, query_embeddings: np.ndarray, normalize: bool) -> np.ndarray:
        """
        Prepare batch query vectors for FAISS search.

        Args:
            query_embeddings: Raw query vectors of shape (n, dim)
            normalize: Whether to L2 normalize vectors

        Returns:
            Prepared queries array. Issue #620.
        """
        queries = np.ascontiguousarray(query_embeddings.astype(np.float32))

        if normalize:
            norms = np.linalg.norm(queries, axis=1, keepdims=True)
            norms[norms == 0] = 1
            queries = queries / norms

        return queries

    def _convert_batch_search_results(
        self, distances: np.ndarray, indices: np.ndarray, num_queries: int
    ) -> List[List["GpuSearchResult"]]:
        """
        Convert FAISS batch search output to lists of GpuSearchResult objects.

        Args:
            distances: Distance array from FAISS of shape (n, k)
            indices: Index array from FAISS of shape (n, k)
            num_queries: Number of queries processed

        Returns:
            List of GpuSearchResult lists, one per query. Issue #620.
        """
        all_results = []
        for q_idx in range(num_queries):
            results = []
            for dist, idx in zip(distances[q_idx], indices[q_idx]):
                if idx == -1:
                    continue

                doc_id = self.id_map.get(idx, f"unknown_{idx}")

                if self.config.index_type in (IndexType.FLAT_IP, IndexType.IVF_FLAT, IndexType.SQ8):
                    score = float(dist)
                else:
                    score = 1.0 / (1.0 + float(dist))

                results.append(GpuSearchResult(doc_id=doc_id, score=score, distance=float(dist)))

            all_results.append(results)

        return all_results

    async def batch_search(
        self,
        query_embeddings: np.ndarray,
        top_k: int = 10,
        normalize: bool = True,
    ) -> Tuple[List[List[GpuSearchResult]], GpuSearchMetrics]:
        """
        Batch search for multiple query vectors.

        Much more efficient than individual searches on GPU.
        Issue #620: Refactored to use extracted helper methods.

        Args:
            query_embeddings: Query vectors of shape (n, dim)
            top_k: Number of results per query
            normalize: Whether to normalize query vectors

        Returns:
            Tuple of (list of results per query, aggregate metrics)
        """
        if self.index is None:
            raise RuntimeError("Index not initialized. Call initialize() first.")

        start_time = time.perf_counter()

        # Issue #620: Use helper for query preparation
        queries = self._prepare_batch_queries(query_embeddings, normalize)

        # Set search parameters
        if hasattr(self.index, "nprobe"):
            self.index.nprobe = self.config.nprobe

        # Execute batch search
        distances, indices = await asyncio.to_thread(self.index.search, queries, top_k)

        # Issue #620: Use helper for result conversion
        all_results = self._convert_batch_search_results(distances, indices, len(queries))

        query_time = (time.perf_counter() - start_time) * 1000

        metrics = GpuSearchMetrics(
            query_time_ms=query_time,
            total_vectors_searched=self.index.ntotal * len(queries),
            results_returned=sum(len(r) for r in all_results),
            backend_used=self.backend,
            gpu_utilized=self.backend == SearchBackend.FAISS_GPU,
            index_type=self.config.index_type.value,
        )

        return all_results, metrics

    async def remove_vectors(self, doc_ids: List[str]) -> int:
        """
        Remove vectors from index by document ID.

        Note: FAISS doesn't support direct removal for most index types.
        This marks vectors as removed and they'll be cleaned up on rebuild.
        """
        removed = 0
        for doc_id in doc_ids:
            if doc_id in self.reverse_id_map:
                internal_id = self.reverse_id_map.pop(doc_id)
                del self.id_map[internal_id]
                removed += 1

        if removed > 0:
            logger.info(f"Marked {removed} vectors for removal. " f"Rebuild index to reclaim space.")

        return removed

    async def save(self, path: str | None = None) -> bool:
        """Save index to disk."""
        save_path = path or self.config.index_path
        if not save_path:
            logger.warning("No save path specified")
            return False

        if self.index is None:
            logger.warning("No index to save")
            return False

        try:
            save_dir = Path(save_path)
            # Issue #358 - avoid blocking
            await asyncio.to_thread(save_dir.mkdir, parents=True, exist_ok=True)

            # For GPU index, transfer to CPU first
            if self.backend == SearchBackend.FAISS_GPU:
                cpu_index = faiss.index_gpu_to_cpu(self.index)
                await asyncio.to_thread(faiss.write_index, cpu_index, str(save_dir / "index.faiss"))
            else:
                await asyncio.to_thread(faiss.write_index, self.index, str(save_dir / "index.faiss"))

            # Save ID mappings
            import json

            # Issue #358 - avoid blocking
            id_map_path = save_dir / "id_map.json"
            id_map_data = json.dumps({str(k): v for k, v in self.id_map.items()}, ensure_ascii=False)

            def _write_id_map():
                with open(id_map_path, "w", encoding="utf-8") as f:
                    f.write(id_map_data)

            await asyncio.to_thread(_write_id_map)

            self.last_save_time = datetime.now(tz=timezone.utc)
            logger.info("✅ Index saved to %s", save_path)
            return True

        except Exception as e:
            logger.error("Failed to save index: %s", e)
            return False

    async def _load_faiss_index(self, load_dir: Path) -> Any:
        """
        Load FAISS index from disk and transfer to GPU if configured.

        Reads the CPU index from disk and optionally transfers it to GPU
        based on configuration settings. Issue #620.

        Args:
            load_dir: Directory containing the index files

        Returns:
            The loaded FAISS index (GPU or CPU)
        """
        cpu_index = await asyncio.to_thread(faiss.read_index, str(load_dir / "index.faiss"))

        if self.config.use_gpu and faiss_gpu_available():
            self.gpu_resources = faiss.StandardGpuResources()
            self.index = faiss.index_cpu_to_gpu(self.gpu_resources, self.config.gpu_device, cpu_index)
            self.backend = SearchBackend.FAISS_GPU
        else:
            self.index = cpu_index
            self.backend = SearchBackend.FAISS_CPU

        return self.index

    async def _load_id_mappings(self, load_dir: Path) -> None:
        """
        Load ID mappings from disk and rebuild reverse mappings.

        Reads the JSON file containing ID-to-document mappings and
        reconstructs internal state. Issue #620.

        Args:
            load_dir: Directory containing the id_map.json file
        """
        import json

        id_map_path = load_dir / "id_map.json"

        def _read_id_map():
            with open(id_map_path, "r", encoding="utf-8") as f:
                return json.load(f)

        raw_map = await asyncio.to_thread(_read_id_map)
        self.id_map = {int(k): v for k, v in raw_map.items()}
        self.reverse_id_map = {v: int(k) for k, v in raw_map.items()}
        self.next_id = max(self.id_map.keys()) + 1 if self.id_map else 0

    async def load(self, path: str | None = None) -> bool:
        """Load index from disk."""
        load_path = path or self.config.index_path
        if not load_path:
            logger.warning("No load path specified")
            return False

        try:
            load_dir = Path(load_path)

            # Issue #358 - avoid blocking
            index_file_exists = await asyncio.to_thread((load_dir / "index.faiss").exists)
            if not index_file_exists:
                logger.warning("No index file found at %s", load_path)
                return False

            await self._load_faiss_index(load_dir)
            await self._load_id_mappings(load_dir)

            self.is_trained = True
            logger.info(
                f"✅ Index loaded from {load_path} " f"({self.index.ntotal} vectors, backend={self.backend.value})"
            )
            return True

        except Exception as e:
            logger.error("Failed to load index: %s", e)
            return False

    async def _maybe_save(self):
        """Save if enough time has passed since last save."""
        if self.last_save_time is None:
            await self.save()
            return

        elapsed = (datetime.now(tz=timezone.utc) - self.last_save_time).total_seconds()
        if elapsed >= self.config.save_interval_seconds:
            await self.save()

    def get_stats(self) -> Dict[str, Any]:
        """Get index statistics."""
        return {
            "initialized": self.index is not None,
            "backend": self.backend.value if self.index else None,
            "index_type": self.config.index_type.value,
            "total_vectors": self.index.ntotal if self.index else 0,
            "embedding_dim": self.config.embedding_dim,
            "is_trained": self.is_trained,
            "gpu_available": faiss_gpu_available(),
            "faiss_available": FAISS_AVAILABLE,
        }


class HybridVectorSearch(AsyncInitializable):
    """
    Hybrid vector search combining FAISS-GPU and ChromaDB.

    ChromaDB handles:
    - Document storage and retrieval
    - Metadata filtering
    - Persistence

    FAISS-GPU handles:
    - Fast similarity computation
    - Batch search optimization
    - Large-scale vector operations

    Issue #3390: Migrated to AsyncInitializable lazy-init pattern.
    """

    def __init__(
        self,
        chromadb_client: BaseClient | None = None,
        config: VectorSearchConfig | None = None,
    ):
        """Initialize hybrid search; FAISS/GPU init is deferred to _initialize_impl."""
        super().__init__(component_name="hybrid_vector_search")
        self.chromadb = chromadb_client
        self.config = config or VectorSearchConfig()
        self.gpu_index = GPUVectorIndex(self.config)
        # Issue #8357: per-collection IVFPQ indexes built/loaded at startup for
        # large collections (≥ ivfpq_min_vectors).
        self._ivfpq_indexes: Dict[str, Any] = {}

    async def _initialize_impl(self) -> bool:
        """Initialize FAISS GPU/CPU index backend."""
        faiss_ok = await self.gpu_index.initialize()

        if faiss_ok:
            logger.info("Hybrid Vector Search initialized with FAISS-GPU")
        else:
            logger.info("Hybrid Vector Search initialized (ChromaDB fallback)")

        # Issue #8357: build or load IVFPQ indexes for each large collection.
        if self.chromadb is not None and FAISS_AVAILABLE:
            await self._init_ivfpq_indexes()

        return True

    async def _init_ivfpq_indexes(self) -> None:
        """Build or load a FAISSIVFPQBuilder index for each large ChromaDB collection.

        Issue #8357: called once at startup.  For collections with a persisted
        index the builder loads from disk (fast).  For new large collections it
        trains and persists (slow, once).  Collections below ivfpq_min_vectors
        are skipped — the flat/IVF FAISS index is sufficient.
        """
        from utils.faiss_ivfpq_builder import FAISSIVFPQBuilder

        try:
            collections = await asyncio.to_thread(self.chromadb.list_collections)
        except Exception as exc:
            logger.warning("IVFPQ startup: could not list collections (%s)", exc)
            return

        for coll in collections:
            name = coll.name if hasattr(coll, "name") else str(coll)
            try:
                collection: BaseCollection = await asyncio.to_thread(self.chromadb.get_collection, name)
                count = await asyncio.to_thread(collection.count)

                if count < self.config.ivfpq_min_vectors:
                    logger.debug(
                        "IVFPQ startup: skipping %s (%d < %d vectors)",
                        name,
                        count,
                        self.config.ivfpq_min_vectors,
                    )
                    continue

                builder = FAISSIVFPQBuilder(
                    dim=self.config.embedding_dim,
                    index_dir=self.config.ivfpq_index_dir,
                    collection_name=name,
                )

                # Try to load persisted index first; only fetch vectors when training.
                index = await builder.load()
                if index is None:
                    all_data = await asyncio.to_thread(collection.get, include=["embeddings"])
                    if all_data.get("embeddings"):
                        vectors = np.array(all_data["embeddings"], dtype=np.float32)
                        index = await builder.build_or_load(vectors)

                if index is not None:
                    self._ivfpq_indexes[name] = index
                    logger.info(
                        "IVFPQ startup: index ready for collection '%s' (%d vectors)",
                        name,
                        count,
                    )

            except Exception as exc:
                logger.warning("IVFPQ startup: failed for collection '%s' (%s)", name, exc)

    async def add_documents(
        self,
        embeddings: np.ndarray,
        doc_ids: List[str],
        documents: List[str] | None = None,
        metadatas: List[Dict[str, Any]] | None = None,
        collection_name: str = "default",
    ) -> int:
        """
        Add documents to both FAISS index and ChromaDB.

        Args:
            embeddings: Document embeddings
            doc_ids: Document IDs
            documents: Document contents (for ChromaDB)
            metadatas: Document metadata (for ChromaDB)
            collection_name: ChromaDB collection name

        Returns:
            Number of documents added
        """
        added = 0

        # Add to FAISS index for fast search
        if self.gpu_index.index is not None:
            added = await self.gpu_index.add_vectors(embeddings, doc_ids)

        # Add to ChromaDB for storage and metadata
        if self.chromadb is not None and documents:
            try:
                collection: BaseCollection = await asyncio.to_thread(
                    self.chromadb.get_or_create_collection, collection_name
                )
                emb_list = embeddings.tolist()
                metadatas_val = metadatas or [{} for _ in doc_ids]
                await asyncio.to_thread(
                    collection.add,
                    ids=doc_ids,
                    embeddings=emb_list,
                    documents=documents,
                    metadatas=metadatas_val,
                )
                if added == 0:
                    added = len(doc_ids)
            except Exception as e:
                logger.error("Failed to add to ChromaDB: %s", e)

        return added

    async def search(
        self,
        query_embedding: np.ndarray,
        top_k: int = 10,
        collection_name: str = "default",
        metadata_filter: Dict[str, Any] | None = None,
        include_documents: bool = True,
    ) -> Tuple[List[GpuSearchResult], GpuSearchMetrics]:
        """
        Hybrid search using FAISS for speed and ChromaDB for documents.

        Args:
            query_embedding: Query vector
            top_k: Number of results
            collection_name: ChromaDB collection name
            metadata_filter: Optional metadata filter (applied in ChromaDB)
            include_documents: Whether to fetch document content

        Returns:
            Tuple of (results with documents, metrics)
        """
        # Try FAISS first for speed
        if self.gpu_index.index is not None and self.gpu_index.index.ntotal > 0:
            results, metrics = await self.gpu_index.search(query_embedding, top_k)
            # Enrich from ChromaDB; a filter is checked there, and one that cannot be checked serves nothing (#19144)
            if metadata_filter and self.chromadb is None:
                logger.warning("GPU search with a metadata filter but no ChromaDB client; serving no results (#19144)")
                results = []
            elif (include_documents or metadata_filter) and self.chromadb is not None and results:
                results = await self._enrich_from_chromadb(results, collection_name, metadata_filter)

            return results, metrics

        # Fallback to ChromaDB
        if self.chromadb is not None:
            return await self._chromadb_search(query_embedding, top_k, collection_name, metadata_filter)

        # No backend available
        return [], GpuSearchMetrics(
            query_time_ms=0,
            total_vectors_searched=0,
            results_returned=0,
            backend_used=SearchBackend.CHROMADB,
            gpu_utilized=False,
            index_type="none",
        )

    def _build_doc_lookup(self, chromadb_results: Dict[str, Any]) -> Dict[str, Any]:
        """Build document lookup dictionary from ChromaDB results.

        Args:
            chromadb_results: Raw results from ChromaDB get operation

        Returns:
            Dictionary mapping doc_id to content and metadata. Issue #620.
        """
        doc_lookup = {}
        if chromadb_results["ids"]:
            for i, doc_id in enumerate(chromadb_results["ids"]):
                doc_lookup[doc_id] = {
                    "content": (chromadb_results["documents"][i] if chromadb_results["documents"] else None),
                    "metadata": (chromadb_results["metadatas"][i] if chromadb_results["metadatas"] else {}),
                }
        return doc_lookup

    async def _enrich_from_chromadb(
        self,
        results: List[GpuSearchResult],
        collection_name: str,
        metadata_filter: Dict[str, Any] | None = None,
    ) -> List[GpuSearchResult]:
        """Fetch document content and metadata from ChromaDB.

        Under a *metadata_filter* a hit is kept only when its metadata was fetched and matches: a hit
        the lookup misses, or a failed lookup, cannot be checked and is dropped (fail closed, #19144).
        """
        try:
            collection: BaseCollection = await asyncio.to_thread(self.chromadb.get_collection, collection_name)
            doc_ids = [r.doc_id for r in results]
            chromadb_results = await asyncio.to_thread(collection.get, ids=doc_ids, include=["documents", "metadatas"])
            doc_lookup = self._build_doc_lookup(chromadb_results)

            enriched = []
            for result in results:
                data = doc_lookup.get(result.doc_id)
                if metadata_filter and (data is None or not self._matches_filter(data["metadata"], metadata_filter)):
                    continue
                if data is not None:
                    result.content = data["content"]
                    result.metadata = data["metadata"]
                enriched.append(result)
            return enriched

        except Exception as e:
            logger.error("Failed to enrich from ChromaDB: %s", e)
            return [] if metadata_filter else results

    def _convert_chromadb_results(self, chromadb_results: Dict[str, Any]) -> List[GpuSearchResult]:
        """
        Convert ChromaDB query results to GpuSearchResult objects.

        Args:
            chromadb_results: Raw results from ChromaDB query

        Returns:
            List of GpuSearchResult objects. Issue #620.
        """
        results = []
        if not chromadb_results["ids"] or not chromadb_results["ids"][0]:
            return results

        for i, doc_id in enumerate(chromadb_results["ids"][0]):
            distance = chromadb_results["distances"][0][i]
            score = 1.0 / (1.0 + distance)

            results.append(
                GpuSearchResult(
                    doc_id=doc_id,
                    score=score,
                    distance=distance,
                    content=(chromadb_results["documents"][0][i] if chromadb_results["documents"] else None),
                    metadata=(chromadb_results["metadatas"][0][i] if chromadb_results["metadatas"] else {}),
                )
            )

        return results

    def _create_error_metrics(self) -> GpuSearchMetrics:
        """
        Create GpuSearchMetrics for error cases.

        Returns:
            GpuSearchMetrics with zero values for error state. Issue #620.
        """
        return GpuSearchMetrics(
            query_time_ms=0,
            total_vectors_searched=0,
            results_returned=0,
            backend_used=SearchBackend.CHROMADB,
            gpu_utilized=False,
            index_type="error",
        )

    async def _chromadb_search(
        self,
        query_embedding: np.ndarray,
        top_k: int,
        collection_name: str,
        metadata_filter: Dict[str, Any] | None = None,
    ) -> Tuple[List[GpuSearchResult], GpuSearchMetrics]:
        """Fallback search using ChromaDB."""
        start_time = time.perf_counter()

        try:
            collection: BaseCollection = await asyncio.to_thread(self.chromadb.get_collection, collection_name)
            where = metadata_filter if metadata_filter else None

            chromadb_results = await asyncio.to_thread(
                collection.query,
                query_embeddings=[query_embedding.tolist()],
                n_results=top_k,
                where=where,
                include=["documents", "metadatas", "distances"],
            )

            # Issue #620: Use helper for result conversion
            results = self._convert_chromadb_results(chromadb_results)
            query_time = (time.perf_counter() - start_time) * 1000
            total_vectors_searched = await asyncio.to_thread(collection.count)

            metrics = GpuSearchMetrics(
                query_time_ms=query_time,
                total_vectors_searched=total_vectors_searched,
                results_returned=len(results),
                backend_used=SearchBackend.CHROMADB,
                gpu_utilized=False,
                index_type="hnsw",
            )

            return results, metrics

        except Exception as e:
            logger.error("ChromaDB search failed: %s", e)
            return [], self._create_error_metrics()

    def _matches_filter(self, metadata: Dict[str, Any], filter_dict: Dict[str, Any]) -> bool:
        """Check metadata against a ChromaDB ``where`` filter (shared evaluator, #18874)."""
        return matches_where(metadata, filter_dict)

    async def sync_from_chromadb(self, collection_name: str = "default") -> int:
        """
        Sync FAISS index from ChromaDB collection.

        Useful for rebuilding GPU index from persistent ChromaDB data.
        """
        if self.chromadb is None:
            logger.warning("ChromaDB not available for sync")
            return 0

        try:
            collection: BaseCollection = await asyncio.to_thread(self.chromadb.get_collection, collection_name)

            # Get all embeddings from ChromaDB
            all_data = await asyncio.to_thread(collection.get, include=["embeddings"])

            if not all_data["ids"] or not all_data["embeddings"]:
                logger.info("No data in ChromaDB collection to sync")
                return 0

            embeddings = np.array(all_data["embeddings"], dtype=np.float32)
            doc_ids = all_data["ids"]

            # Add to FAISS index
            added = await self.gpu_index.add_vectors(embeddings, doc_ids, normalize=True)

            logger.info("✅ Synced %s vectors from ChromaDB to FAISS index", added)
            return added

        except Exception as e:
            logger.error("Failed to sync from ChromaDB: %s", e)
            return 0

    def get_stats(self) -> Dict[str, Any]:
        """Get combined statistics."""
        stats = {
            "initialized": self._initialized,
            "faiss_index": self.gpu_index.get_stats(),
            "chromadb_available": self.chromadb is not None,
        }

        if self.chromadb:
            try:
                collections = self.chromadb.list_collections()
                stats["chromadb_collections"] = len(collections)
            except Exception:
                stats["chromadb_collections"] = "error"

        return stats


# Singleton instance
_hybrid_search: HybridVectorSearch | None = None
_hybrid_search_lock = asyncio.Lock()


async def get_hybrid_vector_search(
    chromadb_client: BaseClient | None = None,
    config: VectorSearchConfig | None = None,
) -> HybridVectorSearch:
    """
    Get or create the singleton hybrid vector search instance.

    Issue #3390: Outer lock guards singleton creation; inner AsyncInitializable
    lock handles idempotent initialization (double-checked locking).

    Args:
        chromadb_client: Optional ChromaDB client (uses existing if not provided)
        config: Optional configuration

    Returns:
        Initialized HybridVectorSearch instance
    """
    global _hybrid_search

    if _hybrid_search is None:
        async with _hybrid_search_lock:
            if _hybrid_search is None:
                _hybrid_search = HybridVectorSearch(chromadb_client=chromadb_client, config=config)

    await _hybrid_search.initialize()
    return _hybrid_search


__all__ = [
    "GPUVectorIndex",
    "HybridVectorSearch",
    "VectorSearchConfig",
    "GpuSearchResult",
    "GpuSearchMetrics",
    "IndexType",
    "SearchBackend",
    "get_hybrid_vector_search",
    "FAISS_AVAILABLE",
    "faiss_gpu_available",
]

# ---------------------------------------------------------------------------
# Issue #3828: VectorSearchEngine adapter
#
# VectorSearchEngine._GPUBackend calls get_hybrid_vector_search() directly and
# converts HybridVectorSearch.GpuSearchResult objects to the canonical form.
# No changes to HybridVectorSearch internals are required; the bridge lives
# entirely in knowledge/vector_search_engine.py.
# ---------------------------------------------------------------------------
