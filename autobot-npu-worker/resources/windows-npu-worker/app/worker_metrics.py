# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the worker reports about itself (#15642).

The figures this process measured, the model-size estimate and the
self-benchmark. Read-only reporting: nothing here changes
worker state, which is why it separates cleanly from the routes that serve it.

This module ships inside the standalone Windows package: PyInstaller's
``installer/npu_worker.spec`` analyses ``app/npu_worker.py`` with
``pathex=[app]``, and ``scripts/install.ps1`` copies only this tree. Nothing
here may import ``autobot_shared`` — it is not on the worker's disk.
"""

import logging
import time
from datetime import datetime
from typing import Any, Dict

from worker_settings import (
    MODEL_SIZE_1B,
    MODEL_SIZE_3B,
    MODEL_SIZE_DEFAULT,
    MODEL_SIZE_EMBED,
)

logger = logging.getLogger(__name__)


class WorkerMetricsMixin:
    """Metrics, status and benchmark reporting for :class:`WindowsNPUWorker`."""

    #: Whether OpenVINO listed an NPU; None while it was not asked or gave no list. ``npu_available`` counts a GPU too.
    npu_present: bool | None = None

    async def measured(self) -> Dict[str, float]:
        """Only what this process counted or timed; what it cannot measure is left out (#24126).

        No interface used here gives the NPU's utilization, temperature, power or memory. The names are those of
        ``autobot_shared/npu_worker_report.py``.
        """
        stats = await self.task_stats.get_all()
        figures = {
            "inference_count": stats["tasks_completed"],
            "failed_count": stats["tasks_failed"],
            "queue_depth": stats["tasks_in_work"],
            "average_inference_time_ms": stats["average_response_time_ms"],
            "cache_hits": stats["cache_hits"],
            "cache_misses": stats["cache_misses"],
            "uptime_seconds": round(time.time() - self.start_time, 1),
        }
        if self._answers_are_simulated():
            del figures["inference_count"], figures["average_inference_time_ms"]
        return {name: value for name, value in figures.items() if value is not None}

    def _answers_are_simulated(self) -> bool:
        """The explicit development mode without a model: its vectors are made up, so nothing was inferred."""
        return self._allow_mock_inference and not (self._use_real_inference and self._model_manager is not None)

    async def heartbeat_figures(self) -> Dict[str, Any]:
        """The worker's state for the next heartbeat, in the words of ``BackendTelemetryClient.update_metrics``."""
        figures = await self.measured()
        return {
            "current_load": figures["queue_depth"],
            "tasks_completed": figures.get("inference_count"),
            "tasks_failed": figures["failed_count"],
            "npu_available": self.npu_available,
            "loaded_models": list(self.loaded_models),
            "metrics": figures,
        }

    def device_in_use(self) -> str | None:
        """The device the model manager selected, or None before it loaded a model."""
        return self._model_manager.selected_device if self._model_manager is not None else None

    def estimate_model_size(self, model_name: str) -> int:
        """Estimate model size in MB using constants"""
        model_lower = model_name.lower()
        if "1b" in model_lower:
            return MODEL_SIZE_1B
        elif "3b" in model_lower:
            return MODEL_SIZE_3B
        elif "embed" in model_lower or "nomic" in model_lower:
            return MODEL_SIZE_EMBED
        else:
            return MODEL_SIZE_DEFAULT

    async def run_benchmark(self) -> Dict[str, Any]:
        """Run performance benchmark"""
        results = {
            "timestamp": datetime.now().isoformat(),
            "worker_id": self.worker_id,
            "npu_available": self.npu_available,
            "benchmarks": {},
        }

        # Embedding benchmark
        test_texts = [
            "Test sentence for embedding generation.",
            "AutoBot is an AI platform.",
            "NPU acceleration improves performance.",
        ]

        start_time = time.time()
        embeddings = await self.generate_npu_embeddings(test_texts, "nomic-embed-text", False, "speed")
        embedding_time = (time.time() - start_time) * 1000

        results["benchmarks"]["embedding_generation"] = {
            "texts_processed": len(test_texts),
            "total_time_ms": embedding_time,
            "avg_time_per_text_ms": embedding_time / len(test_texts),
            "device_used": "NPU" if self.npu_available else "CPU",
        }

        # Search benchmark
        start_time = time.time()
        search_results = await self.perform_semantic_search(
            "test query", embeddings, [{"text": text} for text in test_texts], 3, 0.5
        )
        search_time = (time.time() - start_time) * 1000

        results["benchmarks"]["semantic_search"] = {
            "documents_searched": len(embeddings),
            "results_returned": len(search_results),
            "total_time_ms": search_time,
            "device_used": "NPU" if self.npu_available else "CPU",
        }

        return results
