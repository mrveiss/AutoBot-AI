# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The worker's HTTP surface, minus pairing (#2346, #15642).

Route registration and the handlers behind it: lifecycle events, health and
status, device info, inference, embeddings, semantic search and the model
routes. Pairing has its own module because it owns persisted state; this one
only reads the worker it is mixed into.

This module ships inside the standalone Windows package: PyInstaller's
``installer/npu_worker.spec`` analyses ``app/npu_worker.py`` with
``pathex=[app]``, and ``scripts/install.ps1`` copies only this tree. Nothing
here may import ``autobot_shared`` — it is not on the worker's disk.
"""

import asyncio
import logging
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List

from api_schemas import NPUTaskRequest, NPUTaskResponse, WorkerLogLevel, WorkerModelLoadRequest
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from inference_threads import STOPPING, WorkerStopping
from worker_caller_auth import INSTANCE, MAIN_HOST_ONLY
from worker_settings import DEFAULT_PORT, DEFAULT_SEMANTIC_SEARCH_TOP_K, SUPPORTED_MODELS, TASK_TYPES, config

logger = logging.getLogger(__name__)


class WorkerRoutesMixin:
    """Route registration and handlers for :class:`WindowsNPUWorker`."""

    _preload_failed: bool
    #: Whether OpenVINO listed an NPU; None while it was not asked or gave no list. ``npu_available`` counts a GPU too.
    npu_present: bool | None = None

    def device_in_use(self, model_name: str | None = None) -> str | None:
        """The one name of the device in use (#24280): what the model manager selected, else None.

        None when nothing was selected or the selection was only assumed. A model has the device of its own
        session, because parallel mode puts workloads on different devices.
        """
        if self._model_manager is None:
            return None
        if not model_name:
            return self._model_manager.selected_device
        model = self.loaded_models.get(model_name, {})
        return model["device"] if "device" in model else self._model_manager.device_of(model_name)

    def setup_routes(self):
        """Register all API routes. Issue #2346: decomposed from monolithic method."""
        self._register_lifecycle_events()
        self._register_health_routes()
        self._register_pairing_routes()
        self._register_device_routes()
        self._register_inference_routes()
        self._register_model_routes()
        self._register_log_level_routes()

    def _register_log_level_routes(self):
        """``GET`` and ``PUT /config/logging``: the level this worker logs at, until it restarts (#24450)."""

        @self.app.get("/config/logging")
        async def read_level():
            return {"level": logging.getLevelName(logging.getLogger().getEffectiveLevel())}

        @self.app.put("/config/logging", dependencies=MAIN_HOST_ONLY)
        async def change_level(request: WorkerLogLevel):
            logging.getLogger().setLevel(request.level)
            for name in ("uvicorn.error", "uvicorn.access"):  # uvicorn gave each a level of its own
                logging.getLogger(name).setLevel(request.level)
            logger.warning("The main host set the log level to %s", request.level)
            return {"level": request.level}

    def _register_lifecycle_events(self):
        """Register FastAPI startup and shutdown event handlers."""

        @self.app.on_event("startup")
        async def startup():
            await self.initialize()

        @self.app.on_event("shutdown")
        async def shutdown():
            await self.cleanup()

    def _register_health_routes(self):
        """Register /health and /stats routes."""

        @self.app.get("/health")
        async def health_check():
            """Readiness, and what this worker measured (``autobot_shared/npu_worker_report.py`` has the names)."""
            stats = await self.task_stats.get_all()
            ready = not self._preload_failed or bool(self.loaded_models)

            result = {
                "status": "healthy" if ready else "unhealthy",
                "worker_id": self.worker_id,
                "platform": "windows",
                "port": config.get("service", {}).get("port", DEFAULT_PORT),
                "npu_available": self.npu_available,
                "npu_present": self.npu_present,
                "loaded_models": list(self.loaded_models.keys()),
                "task_types": list(TASK_TYPES),  # the main host sends no other (#24440)
                "device": self.device_in_use(),
                "measured": await self.measured(),
                "stats": stats,
                # With measured.queue_depth: whether a busy worker gets on with its work
                "model_calls": getattr(getattr(self, "_inference_threads", None), "finished", 0),
                "optimization_config": self.npu_optimization,
                "timestamp": datetime.now().isoformat(),
                "paired": self.pairing_status.get("paired", False),
                "pairing_instance": INSTANCE,  # #16658: the main host signs /pair for this process
            }
            if not ready:
                return JSONResponse(status_code=503, content=result)
            return result

        @self.app.get("/stats")
        async def get_detailed_stats():
            """Get detailed worker statistics"""
            stats = await self.task_stats.get_all()
            cache_size = await self.embedding_cache.size()
            cache_hits = await self.task_stats.get("cache_hits")

            return {
                "worker_id": self.worker_id,
                "platform": "windows",
                "uptime_seconds": time.time() - self.start_time,
                "measured": await self.measured(),
                "task_stats": stats,
                "loaded_models": {
                    name: {
                        "device": info.get("device"),
                        "real_inference": not self._is_simulated(name),
                        "estimated_size_mb": info.get("size_mb", 0),
                        "load_time": info.get("load_time", "unknown"),
                        "last_used": info.get("last_used", "never"),
                        "optimized_for_npu": info.get("optimized_for_npu", False),
                        "precision": info.get("precision", "unknown"),
                    }
                    for name, info in self.loaded_models.items()
                },
                "cache_stats": {
                    "embedding_cache_size": cache_size,
                    "cache_hits": cache_hits,
                    "cache_hit_rate": await self._calculate_cache_hit_rate(),
                },
            }

    def _register_device_routes(self):
        """Register /device-info route (Issue #640)."""

        @self.app.get("/device-info")
        async def device_info():
            """
            Get detailed device information including NPU/GPU/CPU status.

            Issue #640: Shows which device is being used for inference.
            Uses ONNX Runtime + OpenVINO EP for proper Intel NPU support.
            """
            info = {
                "worker_id": self.worker_id,
                "npu_available": self.npu_available,
                "real_inference_enabled": self._use_real_inference,
                "backend": "ONNX Runtime + OpenVINO EP",
                "device_priority": [
                    "OpenVINOExecutionProvider (NPU)",
                    "OpenVINOExecutionProvider (GPU)",
                    "DmlExecutionProvider",
                    "CPUExecutionProvider",
                ],
            }

            if self._model_manager is not None:
                try:
                    manager_info = await asyncio.to_thread(self._model_manager.get_device_info)
                    info["model_manager"] = manager_info
                    info["available_providers"] = manager_info.get("available_providers", [])
                    info["directml_available"] = manager_info.get("directml_available", False)
                except Exception as e:
                    logger.error("Error getting model manager device info: %s", e)
                    info["model_manager_error"] = "Failed to retrieve model manager info"
            else:
                info["model_manager"] = None
            # From the same snapshot: a load in another thread may change the selection in between (#24280)
            info["selected_device"] = (info.get("model_manager") or {}).get("selected_device")

            # Add loaded models with their device info
            info["loaded_models"] = {
                name: {
                    "device": model_info.get("device"),
                    "real_inference": not self._is_simulated(name),
                    "optimized_for_npu": model_info.get("optimized_for_npu", False),
                    "backend": model_info.get("backend", "Unknown"),
                }
                for name, model_info in self.loaded_models.items()
            }

            return info

    def _register_inference_routes(self):
        """Register /inference, /embedding/generate, and /search/semantic routes."""

        @self.app.post("/inference", response_model=NPUTaskResponse)
        async def process_inference(request: NPUTaskRequest):
            """Process inference request"""
            return await self._handle_inference(request)

        @self.app.post("/embedding/generate")
        async def generate_embeddings(
            texts: List[str],
            model_name: str = "nomic-embed-text",
            use_cache: bool = True,
            optimization_level: str = "balanced",
        ):
            """Generate embeddings with NPU acceleration"""
            return await self._handle_embedding_generate(texts, model_name, use_cache, optimization_level)

        @self.app.post("/search/semantic")
        async def semantic_search(
            query_text: str,
            document_embeddings: List[List[float]],
            document_metadata: List[Dict[str, Any]],
            top_k: int = DEFAULT_SEMANTIC_SEARCH_TOP_K,
            similarity_threshold: float = 0.7,
        ):
            """Perform semantic search"""
            return await self._handle_semantic_search(
                query_text,
                document_embeddings,
                document_metadata,
                top_k,
                similarity_threshold,
            )

    async def _handle_inference(self, request: NPUTaskRequest) -> NPUTaskResponse:
        """
        Handle POST /inference — run a model inference task.

        Args:
            request: NPUTaskRequest with task_type, model_name, and input_data.

        Returns:
            NPUTaskResponse with result or error.
        """
        task_id = str(uuid.uuid4())
        try:
            start_time = time.time()
            async with self.task_stats.task() as counted:
                result = await self.process_task(task_id, request.dict())
                counted.simulated = result.get("mock", False)
            processing_time = (time.time() - start_time) * 1000

            return NPUTaskResponse(
                task_id=task_id,
                status="completed",
                result=result,
                processing_time_ms=processing_time,
            )
        except WorkerStopping as e:
            raise HTTPException(status_code=503, detail=STOPPING) from e
        except Exception as e:
            logger.error(f"Inference failed for task {task_id}: {e}")
            raise HTTPException(status_code=500, detail="Inference failed") from e

    async def _handle_embedding_generate(
        self,
        texts: List[str],
        model_name: str,
        use_cache: bool,
        optimization_level: str,
    ) -> Dict[str, Any]:
        """
        Handle POST /embedding/generate — generate embeddings with NPU acceleration.

        Issue #640: Returns real inference status alongside embeddings.
        """
        try:
            start_time = time.time()
            async with self.task_stats.task() as counted:
                embeddings, mock, device = await self._generate_npu_embeddings_with_origin(
                    texts, model_name, use_cache, optimization_level
                )
                counted.simulated = mock
            processing_time = (time.time() - start_time) * 1000

            real_inference = not self._is_simulated(model_name)

            return {
                "embeddings": embeddings,
                "mock": mock,
                "model_used": model_name,
                "processing_time_ms": processing_time,
                "texts_processed": len(texts),
                "device": device,
                "real_inference": real_inference,
                "cache_utilized": use_cache,
            }
        except WorkerStopping as e:
            raise HTTPException(status_code=503, detail=STOPPING) from e
        except Exception as e:
            logger.error(f"Embedding generation failed: {e}")
            raise HTTPException(status_code=500, detail="Embedding generation failed") from e

    async def _handle_semantic_search(
        self,
        query_text: str,
        document_embeddings: List[List[float]],
        document_metadata: List[Dict[str, Any]],
        top_k: int,
        similarity_threshold: float,
    ) -> Dict[str, Any]:
        """Handle POST /search/semantic — perform semantic similarity search."""
        try:
            start_time = time.time()
            async with self.task_stats.task() as counted:
                results, mock, device = await self.perform_semantic_search(
                    query_text,
                    document_embeddings,
                    document_metadata,
                    top_k,
                    similarity_threshold,
                )
                counted.simulated = mock
            processing_time = (time.time() - start_time) * 1000

            return {
                "search_results": results,
                "mock": mock,  # the query's vector was made up, so the ranking means nothing
                "query": query_text,
                "documents_searched": len(document_embeddings),
                "results_returned": len(results),
                "processing_time_ms": processing_time,
                "device": device,
            }
        except WorkerStopping as e:
            raise HTTPException(status_code=503, detail=STOPPING) from e
        except Exception as e:
            logger.error(f"Semantic search failed: {e}")
            raise HTTPException(status_code=500, detail="Semantic search failed")

    def _register_model_listing_routes(self):
        """``GET /models`` and ``POST /models/load``, the names the main host's client uses (#24342)."""

        @self.app.get("/models")
        async def models():
            loaded = {
                name: {"real_inference": not self._is_simulated(name), "device": record.get("device")}
                for name, record in self.loaded_models.items()
            }
            return {"loaded_models": loaded, "supported_models": list(SUPPORTED_MODELS)}

        @self.app.post("/models/load", dependencies=MAIN_HOST_ONLY)
        async def load(request: WorkerModelLoadRequest):
            try:
                await self.load_and_optimize_model(request.model_id)
            except Exception as e:
                logger.error("Model load failed for %s: %s", request.model_id, e)
                raise HTTPException(status_code=500, detail="Model load failed") from e
            return {"status": "success", "model_id": request.model_id, "mock": self._is_simulated(request.model_id)}

    def _register_model_routes(self):
        """Register the model routes and /performance/benchmark."""
        self._register_model_listing_routes()

        @self.app.post("/model/optimize", dependencies=MAIN_HOST_ONLY)
        async def optimize_model(model_name: str, optimization_level: str = "balanced"):
            """Optimize model for NPU"""
            try:
                await self.load_and_optimize_model(model_name, optimization_level)
                return {
                    "status": "success",
                    "model": model_name,
                    "optimization_level": optimization_level,
                    "mock": self._is_simulated(model_name),
                    "optimized_for_npu": self.loaded_models.get(model_name, {}).get("optimized_for_npu", False),
                }
            except Exception as e:
                logger.error(f"Model optimization failed: {e}")
                raise HTTPException(status_code=500, detail="Model optimization failed")

        @self.app.get("/performance/benchmark")
        async def benchmark():
            """Run performance benchmark"""
            try:
                results = await self.run_benchmark()
                return {
                    "benchmark_results": results,
                    "timestamp": datetime.now().isoformat(),
                }
            except Exception as e:
                logger.error(f"Benchmark failed: {e}")
                raise HTTPException(status_code=500, detail="Benchmark failed")
