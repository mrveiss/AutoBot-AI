#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
NPU Performance Measurement and Analysis for AutoBot
Comprehensive testing and benchmarking of NPU semantic search acceleration
"""

import asyncio
import logging
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import aiohttp
import numpy as np

logger = logging.getLogger(__name__)

# A backend tool (#18288): it deliberately drives backend internals. It puts the backend and the
# repository root (for `autobot_shared`) on its own path, so it runs from any directory with no
# PYTHONPATH; the backend's Python dependencies must be installed.
_REPO_ROOT = Path(__file__).resolve().parents[4]
for _root in (_REPO_ROOT / "autobot-backend", _REPO_ROOT):
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

# Siblings of this script, found because a script's own directory is on its path.
from npu_perf_http import NPUHttpProbes
from npu_perf_report import _analyze_performance_comparison, _generate_recommendations, print_perf_summary, save_results

from ai_hardware_accelerator import HardwareDevice

# #14518: there is no `utils.logging_manager` on this script's path or
# anywhere in the repo; the canonical logger factory is the shared one.
from autobot_shared.embedding_model import raise_if_embedding_refused
from autobot_shared.logging_manager import get_llm_logger, setup_logging
from constants.network_constants import NetworkConstants
from knowledge.search_filters import SYSTEM_SCOPE
from npu_semantic_search import get_npu_search_engine

logger = get_llm_logger("npu_performance_measurement")


class NPUPerformanceMeasurement(NPUHttpProbes):
    """Comprehensive NPU performance measurement and analysis."""

    @staticmethod
    def _http_session(total_seconds: float) -> aiohttp.ClientSession:
        """One probe's session, opened by this script and not by the module its probes live in."""
        # raw-session: held across the probes of a benchmark, which must not share warm connections
        return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=total_seconds))

    def __init__(self):
        self.npu_worker_url = f"http://{NetworkConstants.NPU_WORKER_VM_IP}:{NetworkConstants.NPU_WORKER_PORT}"
        self.backend_url = f"http://{NetworkConstants.LOCALHOST_IP}" f":{NetworkConstants.BACKEND_PORT}"
        self.results = {}
        self.test_queries = [
            "linux file management commands",
            "docker container orchestration",
            "python async programming patterns",
            "autobot system configuration",
            "redis database optimization",
            "machine learning model deployment",
            "kubernetes cluster management",
            "typescript frontend development",
            "database query optimization",
            "network security protocols",
        ]

    async def run_comprehensive_benchmark(self) -> Dict[str, Any]:
        """Run comprehensive performance benchmark."""
        logger.info("Starting comprehensive NPU performance measurement")

        benchmark_results = {
            "timestamp": datetime.now().isoformat(),
            "test_configuration": {
                "test_queries": len(self.test_queries),
                "npu_worker_url": self.npu_worker_url,
                "backend_url": self.backend_url,
            },
            "hardware_baseline": {},
            "npu_worker_tests": {},
            "semantic_search_tests": {},
            "api_endpoint_tests": {},
            "performance_comparison": {},
            "recommendations": [],
        }

        try:
            await self._run_benchmark_steps(benchmark_results)
            logger.info("Comprehensive benchmark completed successfully")
        except Exception as e:
            logger.error("Benchmark failed: %s", e)
            benchmark_results["error"] = str(e)

        return benchmark_results

    async def _run_benchmark_steps(self, results: Dict[str, Any]):
        """Execute all benchmark steps sequentially.

        Helper for run_comprehensive_benchmark (#825).
        """
        logger.info("Step 1: Measuring hardware baseline performance")
        results["hardware_baseline"] = await self._measure_hardware_baseline()

        logger.info("Step 2: Testing NPU Worker direct performance")
        results["npu_worker_tests"] = await self._test_npu_worker_direct()

        logger.info("Step 3: Testing semantic search engine performance")
        results["semantic_search_tests"] = await self._test_semantic_search_engine()

        logger.info("Step 4: Testing API endpoint performance")
        results["api_endpoint_tests"] = await self._test_api_endpoints()

        logger.info("Step 5: Analyzing performance comparisons")
        results["performance_comparison"] = await _analyze_performance_comparison(results)

        logger.info("Step 6: Generating optimization recommendations")
        results["recommendations"] = await _generate_recommendations(results)

    def _collect_cpu_info(self) -> Dict[str, Any]:
        """Collect CPU and memory information via psutil.

        Helper for _measure_hardware_baseline (#825).
        """
        import psutil

        return {
            "cpu_count": psutil.cpu_count(),
            "cpu_count_logical": psutil.cpu_count(logical=True),
            "cpu_percent": psutil.cpu_percent(interval=1),
            "memory_total_gb": round(psutil.virtual_memory().total / (1024**3), 2),
            "memory_available_gb": round(psutil.virtual_memory().available / (1024**3), 2),
        }

    def _collect_gpu_info(self) -> Dict[str, Any]:
        """Collect GPU information via torch.

        Helper for _measure_hardware_baseline (#825).
        """
        try:
            import torch

            if torch.cuda.is_available():
                gpu_info = {
                    "gpu_available": True,
                    "gpu_name": torch.cuda.get_device_name(0),
                    "gpu_count": torch.cuda.device_count(),
                    "gpu_memory_total_gb": round(
                        torch.cuda.get_device_properties(0).total_memory / (1024**3),
                        2,
                    ),
                }
                torch.cuda.empty_cache()
                gpu_info["gpu_memory_allocated_gb"] = round(torch.cuda.memory_allocated(0) / (1024**3), 2)
                return gpu_info
            return {"gpu_available": False}
        except ImportError:
            return {"gpu_available": False, "torch_not_available": True}

    async def _measure_hardware_baseline(self) -> Dict[str, Any]:
        """Measure hardware baseline performance without NPU acceleration."""
        baseline_results = {
            "cpu_info": {},
            "gpu_info": {},
            "memory_info": {},
            "cpu_embedding_performance": {},
            "gpu_embedding_performance": {},
        }

        try:
            baseline_results["cpu_info"] = self._collect_cpu_info()
            baseline_results["gpu_info"] = self._collect_gpu_info()

            baseline_results["cpu_embedding_performance"] = await self._test_cpu_embedding_performance()

            if baseline_results["gpu_info"].get("gpu_available", False):
                baseline_results["gpu_embedding_performance"] = await self._test_gpu_embedding_performance()

        except Exception as e:
            logger.error("Hardware baseline measurement failed: %s", e)
            baseline_results["error"] = str(e)

        return baseline_results

    async def _test_cpu_embedding_performance(self) -> Dict[str, Any]:
        """Test CPU-only embedding performance."""
        cpu_results = {
            "single_text_times": [],
            "batch_times": {},
            "average_performance": {},
        }

        try:
            from utils.semantic_chunker import get_semantic_chunker

            chunker = get_semantic_chunker()
            original_model = chunker._embedding_model
            chunker._embedding_model = None

            test_text = "This is a test sentence for CPU embedding performance."

            for _i in range(5):
                start_time = time.time()
                chunker.embed_sentences_sync([test_text])
                elapsed = (time.time() - start_time) * 1000
                cpu_results["single_text_times"].append(elapsed)

            cpu_results["batch_times"] = self._run_batch_embedding_test(
                chunker.embed_sentences_sync,
                [1, 5, 10, 25, 50],
            )

            cpu_results["average_performance"] = self._compute_time_stats(cpu_results["single_text_times"])

            chunker._embedding_model = original_model

        except Exception as e:
            logger.error("CPU embedding performance test failed: %s", e)
            cpu_results["error"] = str(e)

        return cpu_results

    async def _test_gpu_embedding_performance(self) -> Dict[str, Any]:
        """Test GPU embedding performance."""
        gpu_results = {
            "single_text_times": [],
            "batch_times": {},
            "average_performance": {},
        }

        try:
            from utils.semantic_chunker import get_semantic_chunker

            chunker = get_semantic_chunker()
            await chunker.load_embedding_model()

            test_text = "This is a test sentence for GPU embedding performance."

            for _i in range(5):
                start_time = time.time()
                await chunker.embed_sentences([test_text])
                elapsed = (time.time() - start_time) * 1000
                gpu_results["single_text_times"].append(elapsed)

            for batch_size in [1, 5, 10, 25, 50, 100]:
                batch_texts = [f"Test sentence number {i} for GPU batch processing." for i in range(batch_size)]
                start_time = time.time()
                await chunker.embed_sentences(batch_texts)
                elapsed = (time.time() - start_time) * 1000
                gpu_results["batch_times"][str(batch_size)] = {
                    "total_time_ms": elapsed,
                    "per_text_ms": elapsed / batch_size,
                }

            gpu_results["average_performance"] = self._compute_time_stats(gpu_results["single_text_times"])

        except Exception as e:
            logger.error("GPU embedding performance test failed: %s", e)
            gpu_results["error"] = str(e)

        return gpu_results

    def _run_batch_embedding_test(self, embed_fn, batch_sizes) -> Dict:
        """Run batch embedding tests across multiple batch sizes.

        Helper for _test_cpu_embedding_performance (#825).
        """
        batch_times = {}
        for batch_size in batch_sizes:
            batch_texts = [f"Test sentence number {i} for batch processing." for i in range(batch_size)]
            start_time = time.time()
            embed_fn(batch_texts)
            elapsed = (time.time() - start_time) * 1000
            batch_times[str(batch_size)] = {
                "total_time_ms": elapsed,
                "per_text_ms": elapsed / batch_size,
            }
        return batch_times

    def _compute_time_stats(self, times: List[float]) -> Dict[str, float]:
        """Compute average/std/min/max statistics for timing data.

        Helper for _test_cpu_embedding_performance (#825).
        """
        return {
            "avg_single_text_ms": np.mean(times),
            "std_single_text_ms": np.std(times),
            "min_single_text_ms": np.min(times),
            "max_single_text_ms": np.max(times),
        }

    async def _run_search_config_test(
        self,
        search_engine,
        config: Dict,
        queries: List[str],
    ) -> List[Dict[str, Any]]:
        """Run search tests for one configuration, for _test_semantic_search_engine (#825)."""
        config_results = []

        for query in queries:
            try:
                start_time = time.time()
                force_device = None
                if config["force_device"]:
                    force_device = HardwareDevice(config["force_device"])

                results, metrics = await search_engine.search(
                    query=query,
                    similarity_top_k=5,
                    enable_npu_acceleration=config["enable_npu"],
                    principal=SYSTEM_SCOPE,
                    force_device=force_device,
                )
                raise_if_embedding_refused(metrics)
                elapsed = (time.time() - start_time) * 1000

                config_results.append(
                    {
                        "query": query,
                        "total_time_ms": elapsed,
                        "results_count": len(results),
                        "device_used": metrics.device_used,
                        "embedding_time_ms": (metrics.embedding_generation_time_ms),
                        "search_time_ms": (metrics.similarity_computation_time_ms),
                        "success": True,
                    }
                )
            except Exception as e:
                config_results.append(
                    {
                        "query": query,
                        "error": str(e),
                        "success": False,
                    }
                )

        return config_results

    def _summarize_config_results(
        self,
        config: Dict,
        config_results: List[Dict],
    ) -> Dict[str, Any]:
        """Summarize results for a single search configuration.

        Helper for _test_semantic_search_engine (#825).
        """
        successful = [r for r in config_results if r["success"]]
        if not successful:
            return {"config": config, "detailed_results": config_results}

        times = [r["total_time_ms"] for r in successful]
        embedding_times = [r["embedding_time_ms"] for r in successful]
        search_times = [r["search_time_ms"] for r in successful]

        return {
            "config": config,
            "avg_total_time_ms": np.mean(times),
            "avg_embedding_time_ms": np.mean(embedding_times),
            "avg_search_time_ms": np.mean(search_times),
            "success_rate": (len(successful) / len(config_results) * 100),
            "detailed_results": config_results,
        }

    async def _test_semantic_search_engine(self) -> Dict[str, Any]:
        """Test the integrated semantic search engine."""
        engine_results = {
            "initialization": {},
            "search_performance": {},
            "hardware_utilization": {},
            "cache_performance": {},
        }

        try:
            start_time = time.time()
            search_engine = await get_npu_search_engine()
            init_time = (time.time() - start_time) * 1000

            engine_results["initialization"] = {
                "init_time_ms": init_time,
                "success": True,
            }

            search_configs = [
                {"enable_npu": True, "force_device": None},
                {"enable_npu": True, "force_device": "npu"},
                {"enable_npu": True, "force_device": "gpu"},
                {"enable_npu": False, "force_device": "cpu"},
            ]

            engine_results["search_performance"] = {}
            queries = self.test_queries[:5]

            for i, config in enumerate(search_configs):
                config_results = await self._run_search_config_test(
                    search_engine,
                    config,
                    queries,
                )
                engine_results["search_performance"][f"config_{i+1}"] = self._summarize_config_results(
                    config, config_results
                )

            engine_results["hardware_utilization"] = await search_engine.get_search_statistics()

        except Exception as e:
            logger.error("Semantic search engine test failed: %s", e)
            engine_results["error"] = str(e)

        return engine_results


async def main():
    """Main function to run NPU performance measurement."""
    logger.info("Starting AutoBot NPU Performance Measurement")
    logger.info("This will comprehensively test NPU semantic search acceleration")

    measurement = NPUPerformanceMeasurement()

    results = await measurement.run_comprehensive_benchmark()
    print_perf_summary(results)

    results_file = save_results(results)
    if results_file:
        logger.info("Detailed results saved to: %s", results_file)

    return results


if __name__ == "__main__":
    setup_logging()
    asyncio.run(main())
