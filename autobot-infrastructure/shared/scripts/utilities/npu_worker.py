#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Windows Native NPU Worker for AutoBot
Processes lightweight AI tasks using Intel NPU hardware acceleration
"""

import asyncio
import json
import logging
import os

# Import centralized Redis client
import sys
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

sys.path.append(os.path.join(os.path.dirname(__file__), "../.."))
from autobot_shared.async_compat import fire_and_forget
from autobot_shared.npu_worker_report import LOADED_MODELS, MEASURED, NPU_PRESENT
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.ssot_config import config

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

PENDING_QUEUE = "npu_tasks_pending"
PROCESSING_QUEUE = "npu_tasks_processing"
COMPLETED_QUEUE = "npu_tasks_completed"
FAILED_QUEUE = "npu_tasks_failed"
# Well below the shared client's socket timeout (5 s): a block as long as that can time out on the client after the
# server has already moved a task
TAKE_BLOCK_S = 1
# Publishes a task's outcome only while its processing entry is there, and removes the entry in the same step, so a
# call the client repeats publishes nothing. KEYS: processing, completed, failed. ARGV: the entry, the outcome, "1"
# for a failed one. The push comes before the removal: a push that errors ends the script, and the entry stays.
_PUBLISH_LUA = """
if not redis.call('LPOS', KEYS[1], ARGV[1]) then return 0 end
if ARGV[3] == '1' then
    redis.call('LPUSH', KEYS[3], ARGV[2])
else
    redis.call('LPUSH', KEYS[2], ARGV[2])
end
redis.call('LREM', KEYS[1], 1, ARGV[1])
return 1
"""


class NPUTaskRequest(BaseModel):
    """NPU task request model."""

    task_type: str
    model_name: str
    input_data: Dict[str, Any]
    priority: int = 1
    timeout_seconds: int = 30


class NPUTaskResponse(BaseModel):
    """NPU task response model."""

    task_id: str
    status: str  # 'completed', 'failed', 'processing'
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    processing_time_ms: Optional[float] = None


class NPUWorker:
    """Windows NPU Worker for AutoBot integration."""

    def __init__(self, redis_host: str = "localhost", redis_port: int = config.port.redis):
        """Initialize NPU worker with Redis connection and FastAPI routes setup."""
        self.worker_id = f"npu_worker_{uuid.uuid4().hex[:8]}"
        self.redis_host = redis_host
        self.redis_port = redis_port
        self.redis_client = None
        self.app = FastAPI(title="AutoBot NPU Worker", version="1.0.0")
        self.npu_available = False
        self.npu_present: Optional[bool] = None  # None while OpenVINO has not listed the devices
        self.loaded_models = {}
        self.failed_count = 0  # the one thing this script counts: every answer it completes is simulated

        # Setup FastAPI routes
        self.setup_routes()

    def _register_lifecycle_handlers(self):
        """
        Register FastAPI lifecycle handlers.

        Helper for setup_routes (#825).
        """

        @self.app.on_event("startup")
        async def startup():
            """Initialize NPU worker on application startup."""
            await self.initialize()

        @self.app.on_event("shutdown")
        async def shutdown():
            """Cleanup NPU worker resources on application shutdown."""
            await self.cleanup()

    def _register_info_endpoints(self):
        """
        Register health and stats endpoints.

        Helper for setup_routes (#825).
        """

        @self.app.get("/health")
        async def health_check():
            """Health check endpoint."""
            return {
                "status": "healthy",
                "worker_id": self.worker_id,
                "npu_available": self.npu_available,
                NPU_PRESENT: self.npu_present,
                LOADED_MODELS: list(self.loaded_models.keys()),
                MEASURED: self.measured(),
                "timestamp": datetime.now().isoformat(),
            }

        @self.app.get("/stats")
        async def get_stats():
            """Get detailed worker statistics."""
            return {
                "worker_id": self.worker_id,
                NPU_PRESENT: self.npu_present,
                MEASURED: self.measured(),
                LOADED_MODELS: {
                    name: {
                        "estimated_size_mb": info.get("size_mb", 0),  # guessed from the name
                        "last_used": info.get("last_used", "never"),
                    }
                    for name, info in self.loaded_models.items()
                },
            }

    def _register_inference_endpoints(self):
        """
        Register inference and model management endpoints.

        Helper for setup_routes (#825).
        """

        @self.app.post("/inference", response_model=NPUTaskResponse)
        async def process_inference(request: NPUTaskRequest):
            """Process direct inference request."""
            task_id = str(uuid.uuid4())

            try:
                start_time = time.time()
                result = await self.process_task(task_id, request.dict())
                end_time = time.time()

                processing_time = (end_time - start_time) * 1000

                return NPUTaskResponse(
                    task_id=task_id,
                    status="completed",
                    result=result,
                    processing_time_ms=processing_time,
                )

            except Exception as e:
                logger.error("Inference failed for task %s: %s", task_id, e, exc_info=True)
                self.failed_count += 1
                return NPUTaskResponse(task_id=task_id, status="failed", error=self._error_for_caller(e))

        @self.app.post("/model/load")
        async def load_model(model_name: str):
            """Load a specific model into NPU memory."""
            try:
                await self.load_model(model_name)
                return {"status": "success", "model": model_name, "loaded": True, "mock": True}  # reads nothing
            except Exception as e:
                logger.error("Failed to load model %s: %s", model_name, e)
                raise HTTPException(status_code=500, detail="Internal server error") from e

        @self.app.get("/models")
        async def list_models():
            """List available and loaded models."""
            return {
                "loaded_models": list(self.loaded_models.keys()),
                "available_models": await self.get_available_models(),
            }

    def measured(self) -> Dict[str, float]:
        """Only what was counted or timed, under the names of ``autobot_shared/npu_worker_report.py`` (#24206)."""
        return {"failed_count": self.failed_count, "uptime_seconds": round(time.time() - self.start_time, 1)}

    def setup_routes(self):
        """Setup FastAPI routes for health, stats, inference, and model management."""
        self._register_lifecycle_handlers()
        self._register_info_endpoints()
        self._register_inference_endpoints()

    async def initialize(self):
        """Initialize NPU worker."""
        self.start_time = time.time()
        logger.info("🚀 Starting NPU Worker %s", self.worker_id)

        # Initialize Redis connection using centralized client
        try:
            # Bytes, not text: an entry that is not UTF-8 must reach the parser, not fail inside the move
            self.redis_client = await get_async_redis_client(database="main", decode_responses=False)
            if self.redis_client:
                logger.info("✅ Connected to Redis via centralized client")
            else:
                logger.warning("⚠️ Redis client not available, continuing without Redis")
        except Exception as e:
            logger.error("❌ Redis connection failed: %s", e)
            self.redis_client = None

        # Initialize NPU
        await self.initialize_npu()

        # Start task processing loop
        if self.redis_client:
            await self._report_unfinished_tasks()
            fire_and_forget(self.task_processing_loop(), name="npu-worker-task-loop")

        logger.info("🎯 NPU Worker initialized - NPU Available: %s", self.npu_available)

    async def initialize_npu(self):
        """Initialize Intel NPU hardware."""
        try:
            # Check if we're on Windows
            import platform

            if platform.system() != "Windows":
                logger.warning("⚠️ NPU worker optimized for Windows - running in fallback mode")
                self.npu_available = False
                return

            # Try to initialize OpenVINO with NPU
            try:
                from openvino.runtime import Core

                core = Core()
                devices = core.available_devices
                npu_devices = [d for d in devices if "NPU" in d]
                self.npu_present = bool(npu_devices) if devices else None

                if npu_devices:
                    self.npu_available = True
                    self.openvino_core = core
                    logger.info("✅ NPU initialized - Devices: %s", npu_devices)

                    # Load default models
                    await self.load_default_models()
                else:
                    logger.warning("⚠️ No NPU devices found - using CPU fallback")
                    self.npu_available = False

            except ImportError:
                logger.error("❌ OpenVINO not installed - install with: pip install openvino")
                self.npu_available = False
            except Exception as e:
                logger.error("❌ NPU initialization failed: %s", e)
                self.npu_available = False

        except Exception as e:
            logger.error("❌ NPU setup error: %s", e)
            self.npu_available = False

    async def load_default_models(self):
        """Load default models optimized for NPU."""
        default_models = [
            "llama3.2:1b-instruct-q4_K_M",  # Fast chat
            "nomic-embed-text",  # Embeddings
        ]

        for model_name in default_models:
            try:
                await self.load_model(model_name)
            except Exception as e:
                logger.warning("⚠️ Failed to load default model %s: %s", model_name, e)

    async def load_model(self, model_name: str):
        """Load model for NPU inference."""
        try:
            start_time = time.time()

            if self.npu_available:
                # Load with OpenVINO NPU optimization
                logger.info("📥 Loading %s for NPU...", model_name)

                # This would be the actual model loading logic
                # For now, simulate the loading process
                await asyncio.sleep(1)  # Simulate loading time

                self.loaded_models[model_name] = {
                    "loaded_at": datetime.now().isoformat(),
                    "load_time": time.time() - start_time,
                    "device": "NPU",
                    "size_mb": self.estimate_model_size(model_name),
                }

                logger.info(f"✅ Model {model_name} loaded on NPU ({time.time() - start_time:.2f}s)")
            else:
                # CPU fallback
                logger.info("📥 Loading %s for CPU fallback...", model_name)
                await asyncio.sleep(0.5)  # Faster CPU loading simulation

                self.loaded_models[model_name] = {
                    "loaded_at": datetime.now().isoformat(),
                    "load_time": time.time() - start_time,
                    "device": "CPU",
                    "size_mb": self.estimate_model_size(model_name),
                }

        except Exception as e:
            logger.error("❌ Failed to load model %s: %s", model_name, e)
            raise

    def estimate_model_size(self, model_name: str) -> int:
        """Estimate model size in MB."""
        if "1b" in model_name.lower():
            return 800
        elif "3b" in model_name.lower():
            return 2000
        elif "embed" in model_name.lower():
            return 300
        else:
            return 1000

    async def _report_unfinished_tasks(self):
        """Say how many taken tasks have no outcome yet; they stay where they are (#24370).

        Another worker on the same queues may be working on one of them, so none is moved back on its own:
        that could run it twice and publish two outcomes.
        """
        try:
            left = await self.redis_client.llen(PROCESSING_QUEUE)
        except Exception as e:
            logger.warning("Could not read %s: %s", PROCESSING_QUEUE, e)
            return
        if left:
            logger.warning(
                "%s task(s) in %s have no outcome. If no other worker runs, move each back with: "
                "LMOVE %s %s RIGHT LEFT",
                left,
                PROCESSING_QUEUE,
                PROCESSING_QUEUE,
                PENDING_QUEUE,
            )

    async def task_processing_loop(self):
        """Main task processing loop from Redis queue."""
        logger.info("🔄 Starting task processing loop")

        while True:
            try:
                await self.take_next_task()
            except Exception as e:
                logger.error("❌ Task processing error: %s", e)
                await asyncio.sleep(1)

    async def take_next_task(self):
        """Move the oldest pending task to the processing queue in one step (Redis 6.2+), and handle it."""
        raw = await self.redis_client.blmove(PENDING_QUEUE, PROCESSING_QUEUE, TAKE_BLOCK_S, src="LEFT", dest="RIGHT")
        if raw is not None:
            await self.handle_queued_task(raw)

    async def handle_queued_task(self, raw):
        """Run a taken task and publish the outcome of that run. ``raw`` is its entry in the processing queue."""
        queue, outcome = await self._outcome_of(raw)
        await self._publish_outcome(raw, queue, outcome)
        if queue == FAILED_QUEUE:
            self.failed_count += 1

    async def _outcome_of(self, raw) -> tuple[str, str]:
        """The queue the outcome belongs to, and the outcome as it is published."""
        try:
            task = json.loads(raw)
        except (ValueError, RecursionError):  # RecursionError: nested too deeply to be read
            task = None
        if not isinstance(task, dict):
            logger.error("❌ A queued task is not a JSON object")
            # Bytes that are no UTF-8 are written as \\xNN, so the answer still holds them
            text = raw.decode("utf-8", errors="backslashreplace") if isinstance(raw, bytes) else raw
            # The entry leaves the processing queue with this answer, so the answer keeps what it held
            return self._failure(None, "Task is not a JSON object", raw_task=text)

        task_id = task.get("task_id")
        try:
            logger.info("🔄 Processing task %s", task_id)
            start_time = time.time()
            result = await self.process_task(task_id, task)
            processing_time = (time.time() - start_time) * 1000
            response = {
                "task_id": task_id,
                "status": "completed",
                "result": result,
                "processing_time_ms": processing_time,
                "worker_id": self.worker_id,
                "completed_at": datetime.now().isoformat(),
            }
            return COMPLETED_QUEUE, json.dumps(response)
        except Exception as e:
            logger.error("❌ Task %s failed: %s", task_id, e, exc_info=True)
            return self._failure(task_id, self._error_for_caller(e))

    @staticmethod
    def _error_for_caller(error: Exception) -> str:
        """The kind of error only: what an exception says stays in the log (#24370)."""
        return f"Task processing failed ({type(error).__name__})"

    def _failure(self, task_id: Optional[str], error: str, **extra: str) -> tuple[str, str]:
        """A failed outcome, for the failed queue."""
        response = {
            "task_id": task_id,
            "status": "failed",
            "error": error,
            "worker_id": self.worker_id,
            "failed_at": datetime.now().isoformat(),
            **extra,
        }
        return FAILED_QUEUE, json.dumps(response)

    async def _publish_outcome(self, raw, queue: str, outcome: str):
        """Publish the outcome and remove the processing entry in one script, at most once for an entry.

        When it fails, no other outcome is made up and the entry stays in the processing queue.
        """
        task_id = json.loads(outcome)["task_id"]
        failed = "1" if queue == FAILED_QUEUE else "0"
        try:
            published = await self.redis_client.eval(
                _PUBLISH_LUA, 3, PROCESSING_QUEUE, COMPLETED_QUEUE, FAILED_QUEUE, raw, outcome, failed
            )
        except Exception:
            logger.error("Task %s: outcome not published to %s; see %s", task_id, queue, PROCESSING_QUEUE)
            raise
        if published:
            logger.info("Task %s: outcome published to %s", task_id, queue)
        else:
            logger.warning("Task %s: its processing entry was already gone; this call published nothing", task_id)

    async def process_task(self, task_id: str, task_data: Dict[str, Any]) -> Dict[str, Any]:
        """Process a specific task."""
        task_type = task_data.get("task_type")
        model_name = task_data.get("model_name")
        input_data = task_data.get("input_data", {})

        # Ensure model is loaded
        if model_name not in self.loaded_models:
            await self.load_model(model_name)

        # Update model last used time
        self.loaded_models[model_name]["last_used"] = datetime.now().isoformat()

        # Process based on task type
        if task_type == "chat_inference":
            return await self.process_chat_task(input_data, model_name)
        elif task_type == "embedding_generation":
            return await self.process_embedding_task(input_data, model_name)
        elif task_type == "text_classification":
            return await self.process_classification_task(input_data, model_name)
        else:
            raise ValueError(f"Unsupported task type: {task_type}")

    async def process_chat_task(self, input_data: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        """Process chat inference task."""
        message = input_data.get("message", "")

        # Simulate NPU inference (replace with actual inference)
        await asyncio.sleep(0.1)  # NPU would be much faster

        return {
            "response": f"Simulated: {message[:50]}..." if len(message) > 50 else f"Simulated: {message}",
            "model_used": model_name,
            "mock": True,
        }

    async def process_embedding_task(self, input_data: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        """Process embedding generation task."""
        text = input_data.get("text", "")

        # Simulate embedding generation (replace with actual)
        await asyncio.sleep(0.05)  # Very fast on NPU

        # Generate dummy embedding vector
        import random

        embedding = [random.random() for _ in range(768)]

        return {
            "embedding": embedding,
            "model_used": model_name,
            "mock": True,
            "text_length": len(text),
        }

    async def process_classification_task(self, input_data: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        """Process text classification task."""
        input_data.get("text", "")

        await asyncio.sleep(0.05)

        return {
            "classification": "positive",
            "model_used": model_name,
            "mock": True,
        }

    async def get_available_models(self) -> List[str]:
        """Get list of available models for NPU."""
        return [
            "llama3.2:1b-instruct-q4_K_M",
            "llama3.2:1b-instruct-q4_K_M",
            "nomic-embed-text",
            "text-classification-model",
        ]

    async def cleanup(self):
        """Cleanup resources."""
        logger.info("🧹 Cleaning up NPU worker resources")
        # Note: Centralized Redis client handles its own cleanup
        # No need to manually close the connection


def main():
    """Main function to run NPU worker with CLI argument parsing."""
    import argparse

    parser = argparse.ArgumentParser(description="AutoBot NPU Worker")
    parser.add_argument("--host", default="0.0.0.0", help="Host to bind to")
    parser.add_argument("--port", default=8080, type=int, help="Port to bind to")
    parser.add_argument("--redis-host", default="localhost", help="Redis host")
    parser.add_argument("--redis-port", default=config.port.redis, type=int, help="Redis port")
    args = parser.parse_args()

    # Create NPU worker
    worker = NPUWorker(redis_host=args.redis_host, redis_port=args.redis_port)

    # Run the server
    logger.info("🚀 Starting NPU Worker on %s:%s", args.host, args.port)
    uvicorn.run(worker.app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
