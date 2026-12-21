# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""FAISS IVFPQ index builder with training, persistence, and recall benchmarking."""

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Mapping, Optional, Tuple

import numpy as np

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from llm_shared.torch_loader import LazyAttr, modules_available

logger = get_logger(__name__)

# IVFPQ parameters tuned for autobot_memory (~545K vectors, 768-dim)
IVFPQ_NLIST = 1024  # ~sqrt(545K) centroids
IVFPQ_M_PQ = 96  # 768-dim / 8 = 96 sub-vectors
IVFPQ_NBITS = 8  # 8-bit codes
IVFPQ_NPROBE = 64  # probe 6% of cells
# Training sample size: the most vectors ever held for training (#23426: env-backed, read from pages).
IVFPQ_TRAIN_SAMPLE = env_int_clamped("AUTOBOT_IVFPQ_TRAIN_SAMPLE", 100_000, min_v=1000, max_v=5_000_000)

# A persisted index is trusted only while its size is within this percentage of the live collection (#23426).
IVFPQ_COUNT_TOLERANCE_PCT = env_int_clamped("AUTOBOT_IVFPQ_COUNT_TOLERANCE_PCT", 5, min_v=0, max_v=100)

# Minimum training vectors per FAISS rule of thumb (nlist * 39)
_MIN_TRAIN_FACTOR = 39

faiss = LazyAttr("faiss")
_FAISS_AVAILABLE = modules_available("faiss")


def _page_vectors(page: Mapping[str, Any]) -> np.ndarray:
    """The float32 matrix of one ``get(include=["embeddings"])`` page."""
    return np.ascontiguousarray(np.asarray(page["embeddings"], dtype=np.float32))


def _fingerprint(path: Path) -> list[int]:
    """``[size, mtime_ns, inode]`` of ``path``: names one written file, and survives ``os.replace`` of it.

    A copy or restore of the index (new inode and mtime) no longer matches its sidecar and forces one rebuild:
    fail-closed, never a pairing of ids with an index they were not built with.
    """
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns, stat.st_ino]


def _atomic_write(path: Path, write: Callable[[Path], None]) -> list[int]:
    """``write`` to a temp file unique to this process and call (same directory), then ``os.replace`` it.

    A fixed temp name let two workers building the same collection overwrite each other's half-written file.
    Returns the fingerprint of the file as written (taken before the rename, so a later writer cannot change it).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        write(tmp)
        fingerprint = _fingerprint(tmp)
        os.replace(tmp, path)
        return fingerprint
    finally:
        tmp.unlink(missing_ok=True)


#: ``load_ids``'s default: fingerprint the index file on disk now. Distinct from a given ``None`` (no file).
_ON_DISK = object()


class FAISSIVFPQBuilder:
    """Builds, trains, and persists a FAISS IndexIVFPQ index."""

    def __init__(self, dim: int, index_dir: str, collection_name: str) -> None:
        self.dim = dim
        self.index_dir = index_dir
        self.collection_name = collection_name

    def _index_path(self) -> Path:
        """Return path to persisted index file."""
        return Path(self.index_dir) / f"{self.collection_name}_ivfpq_d{self.dim}_n{IVFPQ_NLIST}.index"

    async def build_or_load(self, vectors: np.ndarray) -> Optional[Any]:
        """Load persisted index or train a new one from vectors."""
        if not _FAISS_AVAILABLE:
            logger.warning("faiss not available — IVFPQ index disabled")
            return None

        existing = await self.load()
        if existing is not None:
            logger.info("FAISSIVFPQBuilder: loaded persisted index from %s", self._index_path())
            return existing

        return await self.train_and_build(vectors)

    async def train_and_build(self, vectors: np.ndarray) -> Optional[Any]:
        """Train IVFPQ index on vectors and persist it."""
        if not _FAISS_AVAILABLE:
            logger.warning("faiss not available — skipping IVFPQ training")
            return None

        try:
            index = await asyncio.to_thread(self._train_sync, vectors)
            if index is None:
                return None

            path = self._index_path()
            await asyncio.to_thread(self._persist_sync, index, path)
            logger.info("FAISSIVFPQBuilder: trained and persisted IVFPQ index to %s", path)
            return index
        except Exception as exc:
            logger.warning("FAISSIVFPQBuilder: training failed (%s) — no index", exc)
            return None

    def _train_sync(self, vectors: np.ndarray) -> Optional[Any]:
        """Synchronous training logic executed in a thread."""
        min_required = IVFPQ_NLIST * _MIN_TRAIN_FACTOR
        n_vectors = len(vectors)

        if n_vectors < min_required:
            logger.warning(
                "FAISSIVFPQBuilder: only %d vectors provided but IVFPQ requires"
                " at least %d (nlist=%d * %d); training may be poor quality",
                n_vectors,
                min_required,
                IVFPQ_NLIST,
                _MIN_TRAIN_FACTOR,
            )

        # Sub-sample for training if needed
        if n_vectors > IVFPQ_TRAIN_SAMPLE:
            rng = np.random.default_rng(seed=42)
            idx = rng.choice(n_vectors, IVFPQ_TRAIN_SAMPLE, replace=False)
            train_vectors = np.ascontiguousarray(vectors[idx], dtype=np.float32)
        else:
            train_vectors = np.ascontiguousarray(vectors, dtype=np.float32)

        quantizer = faiss.IndexFlatIP(self.dim)
        index = faiss.IndexIVFPQ(quantizer, self.dim, IVFPQ_NLIST, IVFPQ_M_PQ, IVFPQ_NBITS)
        index.train(train_vectors)
        index.add(np.ascontiguousarray(vectors, dtype=np.float32))
        index.nprobe = IVFPQ_NPROBE
        return index

    def _persist_sync(self, index: Any, path: Path) -> list[int]:
        """Write index to disk atomically (unique temp, then ``os.replace``): a crash never leaves a torn index.

        Returns the fingerprint of the index file as written.
        """
        return _atomic_write(path, lambda tmp: faiss.write_index(index, str(tmp)))

    def _ids_path(self) -> Path:
        """Sidecar listing the collection ids in the order they were added to the index."""
        return self._index_path().with_name(self._index_path().name + ".ids.json")

    def _persist_ids_sync(self, ids: list[str], index_fingerprint: list[int]) -> None:
        """Write the ids sidecar atomically, bound to the exact index file it was built with.

        Written after the index: two workers finishing in crossed order leave an index and a sidecar of different
        builds, and the fingerprint then fails to match, so the pair is rebuilt rather than trusted.
        """
        payload = json.dumps({"index": index_fingerprint, "ids": ids})
        _atomic_write(self._ids_path(), lambda tmp: tmp.write_text(payload, encoding="utf-8"))

    async def _index_fingerprint(self) -> Optional[list[int]]:
        """Fingerprint of the persisted index file, or ``None`` when there is none."""
        try:
            return await asyncio.to_thread(_fingerprint, self._index_path())
        except OSError:
            return None

    async def load_ids(self, index_fingerprint: Any = _ON_DISK) -> Optional[list[str]]:
        """Ids in index add order, or ``None`` when no sidecar was persisted or it belongs to another index file.

        ``index_fingerprint`` is the index file as the caller loaded it (default: the file now on disk). A given
        ``None`` (no index file when the caller looked) matches no sidecar, so it never pairs with a later file.
        """
        path = self._ids_path()
        if not await asyncio.to_thread(lambda: path.exists() and self._index_path().exists()):
            return None
        text = await asyncio.to_thread(path.read_text, encoding="utf-8")
        payload = json.loads(text)
        if not isinstance(payload, dict):
            return None  # an older sidecar (a bare list of ids) names no index file: never trusted, so rebuilt
        if index_fingerprint is _ON_DISK:
            index_fingerprint = await self._index_fingerprint()
        if index_fingerprint is None or payload.get("index") != index_fingerprint:
            return None
        ids = payload.get("ids")
        return ids if isinstance(ids, list) else None

    async def load_verified(self, collection_count: int) -> Optional[Any]:
        """Load the persisted index only if it is consistent and current, else ``None`` (the caller rebuilds).

        Consistent: the ids sidecar exists, parses, and ``index.ntotal == len(ids)`` (a torn or half-replaced pair
        fails). Current: ``ntotal`` is within ``IVFPQ_COUNT_TOLERANCE_PCT`` of ``collection_count``.
        """
        fingerprint = await self._index_fingerprint()  # before load(): a replace in between must not pair new ids
        if fingerprint is None:
            logger.debug("FAISSIVFPQBuilder: no index file for %s: rebuild", self.collection_name)
            return None  # no index file when we looked: one that appears now is not the one we fingerprinted
        index = await self.load()
        if index is None:
            return None
        try:
            ids = await self.load_ids(fingerprint)
        except (OSError, ValueError) as exc:
            logger.warning("FAISSIVFPQBuilder: ids sidecar of %s unreadable (%s): rebuild", self.collection_name, exc)
            return None
        allowed = collection_count * IVFPQ_COUNT_TOLERANCE_PCT // 100
        if ids is None or index.ntotal != len(ids) or abs(index.ntotal - collection_count) > allowed:
            logger.warning(
                "FAISSIVFPQBuilder: index of %s is torn or stale (ntotal=%d ids=%s collection=%d): rebuild",
                self.collection_name,
                index.ntotal,
                None if ids is None else len(ids),
                collection_count,
            )
            return None
        return index

    async def train_and_build_paged(
        self,
        open_pages: Callable[[], AsyncIterator[Mapping[str, Any]]],
        open_sample: Optional[Callable[[], AsyncIterator[Mapping[str, Any]]]] = None,
    ) -> Optional[Any]:
        """Train on a bounded sample and add vectors page by page; persist index plus ids sidecar (#23426).

        ``open_pages()`` returns a fresh async iterator of ``get(include=["embeddings"])`` pages each call:
        the training pass reads ``open_sample()`` (default ``open_pages()``; pass evenly spaced pages so the
        sample covers the whole collection) only until ``IVFPQ_TRAIN_SAMPLE`` vectors are held, the second pass
        adds every page. Never holds the whole collection's vectors.

        Returns None only when there is nothing to build (faiss missing, empty sample); a failed build raises
        to the caller, which logs it and retries it rather than treating it as done.
        """
        if not _FAISS_AVAILABLE:
            logger.warning("faiss not available — skipping IVFPQ build")
            return None
        index = await self._train_from_sample(open_sample or open_pages)
        if index is None:
            return None
        ids = await self._add_pages(index, open_pages)
        index_fingerprint = await asyncio.to_thread(self._persist_sync, index, self._index_path())
        await asyncio.to_thread(self._persist_ids_sync, ids, index_fingerprint)
        logger.info("FAISSIVFPQBuilder: built %d vectors, persisted to %s", len(ids), self._index_path())
        return index

    async def _train_from_sample(self, open_pages: Callable[[], AsyncIterator[Mapping[str, Any]]]) -> Optional[Any]:
        """Read pages until the training sample is full, then train a fresh index on it."""
        sample: list[np.ndarray] = []
        held = 0
        async for page in open_pages():
            vectors = _page_vectors(page)
            sample.append(vectors[: IVFPQ_TRAIN_SAMPLE - held])
            held += len(sample[-1])
            if held >= IVFPQ_TRAIN_SAMPLE:
                break
        if not held:
            return None
        return await asyncio.to_thread(self._train_on, np.concatenate(sample))

    def _train_on(self, train_vectors: np.ndarray) -> Any:
        """Create and train an empty IVFPQ index on ``train_vectors`` (blocking; run in a thread)."""
        if len(train_vectors) < IVFPQ_NLIST * _MIN_TRAIN_FACTOR:
            logger.warning(
                "FAISSIVFPQBuilder: only %d training vectors; IVFPQ wants at least %d — quality may be poor",
                len(train_vectors),
                IVFPQ_NLIST * _MIN_TRAIN_FACTOR,
            )
        quantizer = faiss.IndexFlatIP(self.dim)
        index = faiss.IndexIVFPQ(quantizer, self.dim, IVFPQ_NLIST, IVFPQ_M_PQ, IVFPQ_NBITS)
        index.train(np.ascontiguousarray(train_vectors, dtype=np.float32))
        index.nprobe = IVFPQ_NPROBE
        return index

    async def _add_pages(self, index: Any, open_pages: Callable[[], AsyncIterator[Mapping[str, Any]]]) -> list[str]:
        """Add every page's vectors to ``index``; return the ids in add order."""
        ids: list[str] = []
        async for page in open_pages():
            vectors = _page_vectors(page)
            await asyncio.to_thread(index.add, vectors)
            ids.extend(str(i) for i in page["ids"])
        return ids

    async def load(self) -> Optional[Any]:
        """Load persisted index from disk."""
        if not _FAISS_AVAILABLE:
            return None

        path = self._index_path()
        if not path.exists():
            return None

        try:
            index = await asyncio.to_thread(faiss.read_index, str(path))
            index.nprobe = IVFPQ_NPROBE
            return index
        except Exception as exc:
            logger.warning("FAISSIVFPQBuilder: could not load index from %s (%s)", path, exc)
            return None

    async def search(self, index: Any, query: np.ndarray, k: int) -> Tuple[np.ndarray, np.ndarray]:
        """Search index returning (distances, indices)."""
        query_2d = np.ascontiguousarray(query.reshape(1, -1) if query.ndim == 1 else query, dtype=np.float32)
        distances, indices = await asyncio.to_thread(index.search, query_2d, k)
        return distances, indices

    def benchmark_recall(
        self,
        flat_index: Any,
        ivfpq_index: Any,
        queries: np.ndarray,
        k: int = 10,
    ) -> float:
        """Compute recall@k of IVFPQ vs flat ground truth.

        Returns fraction of top-k IDs returned by IVFPQ that appear in the
        flat (exact) result set, averaged across all query vectors.
        """
        queries_f32 = np.ascontiguousarray(queries, dtype=np.float32)
        if queries_f32.ndim == 1:
            queries_f32 = queries_f32.reshape(1, -1)

        _, flat_ids = flat_index.search(queries_f32, k)
        _, ivfpq_ids = ivfpq_index.search(queries_f32, k)

        total_hits = 0
        for flat_row, ivfpq_row in zip(flat_ids, ivfpq_ids):
            flat_set = set(flat_row.tolist())
            hits = sum(1 for i in ivfpq_row if i != -1 and i in flat_set)
            total_hits += hits

        n_queries = queries_f32.shape[0]
        recall = total_hits / (n_queries * k) if n_queries and k else 0.0
        logger.info(
            "FAISSIVFPQBuilder: recall@%d = %.4f over %d queries",
            k,
            recall,
            n_queries,
        )
        return recall
