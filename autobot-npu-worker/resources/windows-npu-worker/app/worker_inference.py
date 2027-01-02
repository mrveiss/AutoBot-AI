# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Serving a task: embeddings, semantic search and the cache (#68, #15642).

The request-time half of the worker. Dispatches a task to the right handler,
generates embeddings through the model manager (falling back to a deterministic
mock when no NPU session exists), answers semantic-search queries, and owns the
cache key and hit-rate arithmetic the embedding cache is measured by.

This module ships inside the standalone Windows package: PyInstaller's
``installer/npu_worker.spec`` analyses ``app/npu_worker.py`` with
``pathex=[app]``, and ``scripts/install.ps1`` copies only this tree. Nothing
here may import ``autobot_shared`` — it is not on the worker's disk.
"""

import asyncio
import hashlib
import logging
import math
import time
from datetime import datetime
from typing import Any, Dict, List

import numpy as np
from inference_threads import InferenceThreads
from worker_settings import (
    DEFAULT_NPU_BATCH_SIZE,
    DEFAULT_SEMANTIC_SEARCH_TOP_K,
    EMBEDDING_DIM_DEFAULT,
    EMBEDDING_DIM_NOMIC,
    TASK_TYPES,
    get_max_concurrent_tasks,
)

logger = logging.getLogger(__name__)


class WorkerInferenceMixin:
    """Task dispatch, embedding generation and search for :class:`WindowsNPUWorker`."""

    _inference_threads: InferenceThreads | None = None

    @property
    def inference_threads(self) -> InferenceThreads:
        """Made at the first real model call."""
        if self._inference_threads is None:
            self._inference_threads = InferenceThreads(get_max_concurrent_tasks())
        return self._inference_threads

    def _is_simulated(self, model_name: str) -> bool:
        """Whether this model's output is made up (#24384): as its load was recorded, else as the worker is set up.

        A real load that failed, with simulated loads allowed, is recorded as simulated, and answers as one.
        """
        record = self.loaded_models.get(model_name, {})
        if "real_inference" in record:
            return not record["real_inference"]
        return not (self._use_real_inference and self._model_manager is not None)

    async def _embed_with_origin(self, text: str, model_name: str) -> tuple[List[float], bool, str | None]:
        """:meth:`_generate_embedding_with_origin`, a real model's call in a thread (#24371)."""
        if self._is_simulated(model_name):
            return self._generate_embedding_with_origin(text, model_name)
        return await self.inference_threads.run(model_name, self._generate_embedding_with_origin, text, model_name)

    async def process_task(self, task_id: str, task_data: Dict[str, Any]) -> Dict[str, Any]:
        """Process task"""
        handlers = dict(zip(TASK_TYPES, (self.process_embedding_task, self.process_search_task), strict=True))
        task_type = task_data.get("task_type")
        model_name = task_data.get("model_name")
        input_data = task_data.get("input_data", {})

        if task_type not in handlers:  # before a load: a refused task leaves no model behind
            raise ValueError(f"Unsupported task type: {task_type}")

        if model_name not in self.loaded_models:
            await self.load_and_optimize_model(model_name)

        self.loaded_models[model_name]["last_used"] = datetime.now().isoformat()

        return await handlers[task_type](input_data, model_name)

    async def process_search_task(self, input_data: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        """Rank the sent documents against the query, both embedded with *model_name* (#24342).

        At most as many documents as the embedding cache holds; the tokenizer cuts each at the model's length.
        """
        query, documents = input_data.get("query"), input_data.get("documents")
        if not (isinstance(query, str) and query):
            raise ValueError("A search needs a query")
        if not (isinstance(documents, list) and all(isinstance(text, str) for text in documents)):
            raise ValueError("A search needs a list of document texts")
        if len(documents) > self.embedding_cache.max_size:
            raise ValueError(f"A search takes at most {self.embedding_cache.max_size} documents")
        if not documents:
            simulated = self._is_simulated(model_name)
            return {"search_results": [], "mock": simulated, "model_used": model_name, "device": None}

        vectors, mock_documents, _ = await self._generate_npu_embeddings_with_origin(
            documents, model_name, True, "speed"
        )
        results, mock_query, device = await self.perform_semantic_search(
            query,
            vectors,
            [{"text": text} for text in documents],
            max(0, int(input_data.get("top_k", DEFAULT_SEMANTIC_SEARCH_TOP_K))),
            float(input_data.get("similarity_threshold", -math.inf)),
            model_name,
        )
        mock = mock_documents or mock_query
        return {"search_results": results, "mock": mock, "model_used": model_name, "device": device}

    async def process_embedding_task(self, input_data: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        """Process embedding task with thread-safe cache and stats (Issue #68)"""
        text = input_data.get("text", "")
        cache_key = self._generate_cache_key(text, model_name)

        # Check cache (thread-safe LRU cache with TTL)
        cached_embedding = await self.embedding_cache.get(cache_key)
        if cached_embedding is not None:
            await self.task_stats.increment("cache_hits")
            embedding, mock, device = cached_embedding
            return {
                "embedding": embedding,
                "mock": mock,
                "model_used": model_name,
                "device": device,
                "cache_hit": True,
            }

        await self.task_stats.increment("cache_misses")
        start_time = time.time()
        embedding, mock, device = await self._embed_with_origin(text, model_name)
        processing_time = (time.time() - start_time) * 1000

        # Store in cache (LRU cache handles eviction automatically)
        await self.embedding_cache.set(cache_key, (embedding, mock, device))

        if not mock:
            await self.task_stats.increment("embedding_generations")

        return {
            "embedding": embedding,
            "mock": mock,
            "model_used": model_name,
            "device": device,
            "processing_time_ms": processing_time,
            "cache_hit": False,
        }

    async def generate_npu_embeddings(
        self,
        texts: List[str],
        model_name: str,
        use_cache: bool,
        optimization_level: str,
    ) -> List[List[float]]:
        """Generate embeddings for multiple texts with thread-safe cache (Issue #68)"""
        embeddings, _, _ = await self._generate_npu_embeddings_with_origin(
            texts, model_name, use_cache, optimization_level
        )
        return embeddings

    async def _generate_npu_embeddings_with_origin(
        self, texts: List[str], model_name: str, use_cache: bool, optimization_level: str
    ) -> tuple[List[List[float]], bool, str | None]:
        """Generate embeddings; report whether any is a mock, and the one device that made them all, if one did."""
        embeddings = []
        any_mock = False
        devices: set[str | None] = set()
        batch_size = self.npu_optimization.get("batch_size", DEFAULT_NPU_BATCH_SIZE)

        for i in range(0, len(texts), batch_size):
            batch_texts = texts[i : i + batch_size]
            batch_embeddings = []

            for text in batch_texts:
                cache_key = self._generate_cache_key(text, model_name)

                if use_cache:
                    cached = await self.embedding_cache.get(cache_key)
                    if cached is not None:
                        embedding, mock, device = cached
                        batch_embeddings.append(embedding)
                        any_mock = any_mock or mock
                        devices.add(device)
                        await self.task_stats.increment("cache_hits")
                        continue
                    await self.task_stats.increment("cache_misses")

                embedding, mock, device = await self._embed_with_origin(text, model_name)
                batch_embeddings.append(embedding)
                any_mock = any_mock or mock
                devices.add(device)

                if use_cache:
                    await self.embedding_cache.set(cache_key, (embedding, mock, device))

            embeddings.extend(batch_embeddings)
            await asyncio.sleep(0.001)

        return embeddings, any_mock, devices.pop() if len(devices) == 1 else None

    async def perform_semantic_search(
        self,
        query_text: str,
        document_embeddings: List[List[float]],
        document_metadata: List[Dict[str, Any]],
        top_k: int,
        similarity_threshold: float,
        model_name: str = "nomic-embed-text",
    ) -> tuple[List[Dict[str, Any]], bool, str | None]:
        """Perform semantic search; the results, and whether and where the query's vector was made (#24280)."""
        query_embedding, mock, device = await self._generate_npu_embeddings_with_origin(
            [query_text], model_name, True, "speed"
        )
        query_vector = np.array(query_embedding[0])

        document_vectors = np.array(document_embeddings)

        if self.npu_available:
            await asyncio.sleep(0.005)
        else:
            await asyncio.sleep(0.02)

        # Compute cosine similarities
        query_norm = query_vector / np.linalg.norm(query_vector)
        doc_norms = document_vectors / np.linalg.norm(document_vectors, axis=1, keepdims=True)
        similarities = np.dot(doc_norms, query_norm)

        results = []
        for i, similarity in enumerate(similarities):
            if similarity >= similarity_threshold:
                results.append(
                    {
                        "index": i,
                        "similarity": float(similarity),
                        "metadata": (document_metadata[i] if i < len(document_metadata) else {}),
                    }
                )

        results.sort(key=lambda x: x["similarity"], reverse=True)
        if not mock:
            await self.task_stats.increment("semantic_searches")

        return results[:top_k], mock, device

    def _generate_embedding(self, text: str, model_name: str) -> List[float]:
        """
        Generate an embedding using real OpenVINO inference.

        Issue #640: Replaces mock embeddings with real NPU inference.
        Mock vectors are available only when explicitly enabled for development
        or tests. Production requests fail loudly instead of returning data
        that can be cached and indexed as real.
        """
        embedding, _, _ = self._generate_embedding_with_origin(text, model_name)
        return embedding

    def _generate_embedding_with_origin(self, text: str, model_name: str) -> tuple[List[float], bool, str | None]:
        """Return the vector, whether the mock backend made it, and the device that ran (None for a mock)."""
        if not self._is_simulated(model_name):
            try:
                embedding = self._model_manager.generate_embedding(text, model_name)
                return embedding, False, self.device_in_use(model_name)
            except Exception as e:
                logger.error("Real inference failed for %s: %s", model_name, e)
                raise RuntimeError(f"Embedding inference failed for {model_name}: {e}") from e

        if self._allow_mock_inference:
            logger.warning("Using explicit mock inference for %s", model_name)
            return self._generate_mock_embedding(text, model_name), True, None

        raise RuntimeError(f"Embedding inference is unavailable for {model_name}")

    def _generate_mock_embedding(self, text: str, model_name: str) -> List[float]:
        """Generate mock embedding using deterministic hash (fallback)."""
        import random

        # Use hashlib from top-level imports for deterministic embedding
        hash_obj = hashlib.md5(f"{text}{model_name}".encode(), usedforsecurity=False)
        random.seed(int(hash_obj.hexdigest(), 16) % (2**32))

        # Use constants for embedding dimensions
        dim = EMBEDDING_DIM_NOMIC if "nomic" in model_name.lower() else EMBEDDING_DIM_DEFAULT
        embedding = [random.uniform(-1, 1) for _ in range(dim)]  # nosec B311  # deterministic mock, not security

        # Normalize
        norm = sum(x**2 for x in embedding) ** 0.5
        embedding = [x / norm for x in embedding]

        return embedding

    def _generate_cache_key(self, text: str, model_name: str) -> str:
        """Generate cache key using hashlib from top-level imports"""
        return hashlib.md5(f"{text}:{model_name}".encode(), usedforsecurity=False).hexdigest()

    async def _calculate_cache_hit_rate(self) -> float:
        """The share of cache lookups that found an entry, in percent."""
        hits = await self.task_stats.get("cache_hits")
        total = hits + await self.task_stats.get("cache_misses")
        return (hits / total * 100) if total > 0 else 0.0
