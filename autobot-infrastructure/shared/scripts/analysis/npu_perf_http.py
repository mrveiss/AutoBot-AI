# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The HTTP probes of ``npu_performance_measurement.py``: the NPU Worker and the backend's search API."""

import time
from typing import Any, Dict, List

import aiohttp
import numpy as np

from autobot_shared.logging_manager import get_llm_logger

logger = get_llm_logger("npu_performance_measurement")


class NPUHttpProbes:
    """Probes over HTTP, using the host class's URLs and test queries."""

    async def _test_npu_worker_direct(self) -> Dict[str, Any]:
        """Test NPU Worker direct API performance."""
        npu_results = {
            "connectivity": {},
            "health_check": {},
            "embedding_generation": {},
            "semantic_search": {},
            "model_optimization": {},
        }

        try:
            start_time = time.time()
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                npu_results["connectivity"] = await self._check_npu_connectivity(session, start_time)
                if npu_results["connectivity"].get("npu_available"):
                    npu_results["health_check"] = npu_results["connectivity"].pop("_health_data", {})

                if npu_results["connectivity"]["success"]:
                    npu_results["embedding_generation"] = await self._test_npu_embedding_generation(session)
                    npu_results["semantic_search"] = await self._test_npu_semantic_search(session)

        except Exception as e:
            logger.error("NPU Worker direct test failed: %s", e)
            npu_results["error"] = str(e)

        return npu_results

    async def _check_npu_connectivity(
        self,
        session,
        start_time: float,
    ) -> Dict[str, Any]:
        """Check NPU worker connectivity and health.

        Helper for _test_npu_worker_direct (#825).
        """
        try:
            async with session.get(f"{self.npu_worker_url}/health") as response:
                elapsed = (time.time() - start_time) * 1000
                if response.status == 200:
                    health_data = await response.json()
                    return {
                        "success": True,
                        "response_time_ms": elapsed,
                        "npu_available": health_data.get("npu_available", False),
                        "_health_data": health_data,
                    }
                return {
                    "success": False,
                    "status_code": response.status,
                    "response_time_ms": elapsed,
                }
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "response_time_ms": (time.time() - start_time) * 1000,
            }

    async def _test_single_npu_embedding(
        self,
        session,
        text: str,
    ) -> Dict[str, Any]:
        """Test a single NPU embedding generation request.

        Helper for _test_npu_embedding_generation (#825).
        """
        start_time = time.time()
        async with session.post(
            f"{self.npu_worker_url}/embedding/generate",
            json={
                "texts": [text],
                "model_name": "nomic-embed-text",
                "use_cache": False,
                "optimization_level": "speed",
            },
        ) as response:
            if response.status == 200:
                result = await response.json()
                elapsed = (time.time() - start_time) * 1000
                return {
                    "text": text,
                    "processing_time_ms": elapsed,
                    "npu_time_ms": result.get("processing_time_ms", 0),
                    "device_used": result.get("device", "unknown"),
                    "embedding_dimension": len(result.get("embeddings", [])),
                    "success": True,
                }
            return {
                "text": text,
                "error": f"HTTP {response.status}",
                "success": False,
            }

    async def _test_npu_batch_embedding(
        self,
        session,
        batch_size: int,
    ) -> Dict[str, Any]:
        """Test a batch NPU embedding generation request.

        Helper for _test_npu_embedding_generation (#825).
        """
        batch_texts = [f"Batch test sentence {i}" for i in range(batch_size)]
        start_time = time.time()
        async with session.post(
            f"{self.npu_worker_url}/embedding/generate",
            json={
                "texts": batch_texts,
                "model_name": "nomic-embed-text",
                "use_cache": False,
                "optimization_level": "balanced",
            },
        ) as response:
            if response.status == 200:
                result = await response.json()
                elapsed = (time.time() - start_time) * 1000
                return {
                    "total_time_ms": elapsed,
                    "npu_time_ms": result.get("processing_time_ms", 0),
                    "per_text_ms": elapsed / batch_size,
                    "device_used": result.get("device", "unknown"),
                    "texts_processed": result.get("texts_processed", 0),
                    "success": True,
                }
            return {
                "error": f"HTTP {response.status}",
                "success": False,
            }

    async def _test_npu_embedding_generation(self, session: aiohttp.ClientSession) -> Dict[str, Any]:
        """Test NPU Worker embedding generation."""
        embedding_results = {
            "single_embeddings": [],
            "batch_embeddings": {},
            "performance_metrics": {},
        }

        try:
            test_texts = [
                "NPU embedding generation test",
                "AutoBot semantic search optimization",
                "Intel NPU hardware acceleration",
            ]

            for text in test_texts:
                result = await self._test_single_npu_embedding(session, text)
                embedding_results["single_embeddings"].append(result)

            for batch_size in [5, 10, 25]:
                batch_result = await self._test_npu_batch_embedding(
                    session,
                    batch_size,
                )
                embedding_results["batch_embeddings"][str(batch_size)] = batch_result

            embedding_results["performance_metrics"] = self._calc_embedding_metrics(
                embedding_results["single_embeddings"]
            )

        except Exception as e:
            logger.error("NPU embedding generation test failed: %s", e)
            embedding_results["error"] = str(e)

        return embedding_results

    def _calc_embedding_metrics(
        self,
        single_results: List[Dict],
    ) -> Dict[str, Any]:
        """Calculate performance metrics from single embedding results.

        Helper for _test_npu_embedding_generation (#825).
        """
        successful = [r for r in single_results if r["success"]]
        if not successful:
            return {}

        times = [r["processing_time_ms"] for r in successful]
        return {
            "avg_single_time_ms": np.mean(times),
            "min_single_time_ms": np.min(times),
            "max_single_time_ms": np.max(times),
            "std_single_time_ms": np.std(times),
            "success_rate": len(successful) / len(single_results) * 100,
        }

    async def _run_semantic_search_queries(
        self,
        session,
        document_embeddings,
        test_documents,
    ) -> List[Dict[str, Any]]:
        """Run semantic search queries against NPU worker.

        Helper for _test_npu_semantic_search (#825).
        """
        test_queries = [
            "file operations in linux",
            "container management",
            "async python programming",
        ]
        results = []

        for query in test_queries:
            start_time = time.time()
            async with session.post(
                f"{self.npu_worker_url}/search/semantic",
                json={
                    "query_text": query,
                    "document_embeddings": document_embeddings,
                    "document_metadata": [{"text": doc} for doc in test_documents],
                    "top_k": 3,
                    "similarity_threshold": 0.5,
                },
            ) as search_response:
                if search_response.status == 200:
                    search_result = await search_response.json()
                    elapsed = (time.time() - start_time) * 1000
                    results.append(
                        {
                            "query": query,
                            "total_time_ms": elapsed,
                            "npu_time_ms": search_result.get("processing_time_ms", 0),
                            "documents_searched": search_result.get("documents_searched", 0),
                            "results_returned": search_result.get("results_returned", 0),
                            "device_used": search_result.get("device", "unknown"),
                            "success": True,
                        }
                    )
                else:
                    results.append(
                        {
                            "query": query,
                            "error": f"HTTP {search_response.status}",
                            "success": False,
                        }
                    )

        return results

    async def _test_npu_semantic_search(self, session: aiohttp.ClientSession) -> Dict[str, Any]:
        """Test NPU Worker semantic search."""
        search_results = {"search_tests": [], "performance_metrics": {}}

        try:
            test_documents = [
                "Linux system administration and file management",
                "Docker container orchestration and deployment",
                "Python programming and async development",
                "AutoBot configuration and setup procedures",
                "Redis database optimization and management",
            ]

            async with session.post(
                f"{self.npu_worker_url}/embedding/generate",
                json={
                    "texts": test_documents,
                    "model_name": "nomic-embed-text",
                    "use_cache": True,
                    "optimization_level": "balanced",
                },
            ) as response:
                if response.status == 200:
                    embedding_result = await response.json()
                    doc_embeddings = embedding_result.get("embeddings", [])

                    search_results["search_tests"] = await self._run_semantic_search_queries(
                        session,
                        doc_embeddings,
                        test_documents,
                    )

                    successful = [r for r in search_results["search_tests"] if r["success"]]
                    if successful:
                        times = [r["total_time_ms"] for r in successful]
                        search_results["performance_metrics"] = {
                            "avg_search_time_ms": np.mean(times),
                            "min_search_time_ms": np.min(times),
                            "max_search_time_ms": np.max(times),
                            "success_rate": (len(successful) / len(search_results["search_tests"]) * 100),
                        }

        except Exception as e:
            logger.error("NPU semantic search test failed: %s", e)
            search_results["error"] = str(e)

        return search_results

    async def _test_api_health_check(self, session) -> Dict[str, Any]:
        """Test the search API health endpoint.

        Helper for _test_api_endpoints (#825).
        """
        start_time = time.time()
        async with session.get(f"{self.backend_url}/api/search/health") as response:
            elapsed = (time.time() - start_time) * 1000
            if response.status == 200:
                return {
                    "success": True,
                    "response_time_ms": elapsed,
                    "data": await response.json(),
                }
            return {
                "success": False,
                "status_code": response.status,
                "response_time_ms": elapsed,
            }

    async def _test_api_semantic_search(
        self,
        session,
        queries: List[str],
    ) -> Dict[str, Any]:
        """Test the semantic search API endpoint.

        Helper for _test_api_endpoints (#825).
        """
        search_tests = []
        for query in queries:
            start_time = time.time()
            async with session.post(
                f"{self.backend_url}/api/search/semantic",
                json={
                    "query": query,
                    "similarity_top_k": 5,
                    "enable_npu_acceleration": True,
                },
            ) as response:
                elapsed = (time.time() - start_time) * 1000
                if response.status == 200:
                    data = await response.json()
                    search_tests.append(
                        {
                            "query": query,
                            "response_time_ms": elapsed,
                            "api_search_time_ms": data.get("search_time_ms", 0),
                            "results_count": data.get("total_results", 0),
                            "device_used": data.get("device_used", "unknown"),
                            "success": True,
                        }
                    )
                else:
                    search_tests.append(
                        {
                            "query": query,
                            "error": f"HTTP {response.status}",
                            "success": False,
                        }
                    )

        avg_time = 0
        successful = [t for t in search_tests if t["success"]]
        if successful:
            avg_time = np.mean([t["response_time_ms"] for t in successful])

        return {"tests": search_tests, "avg_response_time_ms": avg_time}

    async def _test_api_hardware_status(self, session) -> Dict[str, Any]:
        """Test the hardware status API endpoint.

        Helper for _test_api_endpoints (#825).
        """
        start_time = time.time()
        async with session.get(f"{self.backend_url}/api/search/hardware/status") as response:
            if response.status == 200:
                return {
                    "success": True,
                    "response_time_ms": (time.time() - start_time) * 1000,
                    "data": await response.json(),
                }
            return {
                "success": False,
                "status_code": response.status,
            }

    async def _test_api_endpoints(self) -> Dict[str, Any]:
        """Test the enhanced search API endpoints."""
        api_results = {
            "health_check": {},
            "semantic_search": {},
            "hardware_status": {},
            "benchmark": {},
        }

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                api_results["health_check"] = await self._test_api_health_check(session)

                if api_results["health_check"]["success"]:
                    api_results["semantic_search"] = await self._test_api_semantic_search(
                        session,
                        self.test_queries[:3],
                    )
                    api_results["hardware_status"] = await self._test_api_hardware_status(session)

        except Exception as e:
            logger.error("API endpoint test failed: %s", e)
            api_results["error"] = str(e)

        return api_results
