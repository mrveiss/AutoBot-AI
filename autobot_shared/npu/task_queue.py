# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The queue of NPU tasks in front of one worker client, and the fallback around it (#12656)."""

import asyncio
from typing import Any, Awaitable, Callable, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.npu.integration import NPUWorkerClient
from autobot_shared.ssot_constants import LLMDefaults, TimingConstants

logger = get_logger(__name__)


class NPUTaskQueue:
    """Queue for managing NPU processing tasks (Issue #376 - use named constants)."""

    def __init__(
        self,
        npu_client: NPUWorkerClient,
        max_concurrent: int = LLMDefaults.DEFAULT_CONCURRENT_WORKERS,
    ):
        """Initialize task queue with NPU client and worker pool."""
        self.npu_client = npu_client
        self.max_concurrent = max_concurrent
        self.queue: "asyncio.Queue[Dict[str, Any]]" = asyncio.Queue()
        self.workers: List["asyncio.Task[None]"] = []
        self.running = False

    async def start_workers(self):
        """Start background worker tasks"""
        self.running = True
        for i in range(self.max_concurrent):
            worker = asyncio.create_task(self._worker(f"npu_worker_{i}"))
            self.workers.append(worker)
        logger.info("Started %s NPU workers", self.max_concurrent)

    async def stop_workers(self):
        """Stop background worker tasks"""
        self.running = False
        for worker in self.workers:
            worker.cancel()
        await asyncio.gather(*self.workers, return_exceptions=True)
        self.workers = []
        logger.info("Stopped NPU workers")

    async def _worker(self, worker_id: str):
        """Background worker that processes NPU tasks"""
        logger.info("NPU worker %s started", worker_id)
        while self.running:
            try:
                # Wait for task with timeout to allow graceful shutdown
                task_data = await asyncio.wait_for(self.queue.get(), timeout=TimingConstants.STANDARD_DELAY)

                logger.debug(f"Worker {worker_id} processing task: {task_data['task_type']}")

                # Process the task
                result = await self.npu_client.offload_heavy_processing(task_data["task_type"], task_data["data"])

                # Set result in the future
                if not task_data["future"].done():
                    task_data["future"].set_result(result)

                # Mark task as done
                self.queue.task_done()

            except asyncio.TimeoutError:
                continue  # No task available, continue loop
            except Exception as e:
                logger.error("NPU worker %s error: %s", worker_id, e)
                if "future" in locals() and not task_data["future"].done():
                    task_data["future"].set_exception(e)

    async def submit_task(self, task_type: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Submit a task to the NPU queue"""
        if not self.running:
            await self.start_workers()

        future: "asyncio.Future[Dict[str, Any]]" = asyncio.Future()
        task_data = {"task_type": task_type, "data": data, "future": future}

        await self.queue.put(task_data)

        try:
            # Wait for result with timeout (Issue #376 - use named constants)
            result = await asyncio.wait_for(future, timeout=TimingConstants.SHORT_TIMEOUT)
            return result
        except asyncio.TimeoutError:
            return {"success": False, "error": "NPU task timeout", "fallback": True}


async def process_with_npu_queue_fallback(
    task_type: str,
    data: Dict[str, Any],
    fallback_func: Callable[[], Awaitable[Dict[str, Any]]],
    queue_getter: Callable[[], Awaitable["NPUTaskQueue"]],
) -> Dict[str, Any]:
    """Try the NPU worker, falling back to local processing if unavailable.

    ``queue_getter`` is injected because the task queue is a per-process
    singleton owned by whichever side is calling — the backend and the worker
    each have their own. Sharing the logic without sharing the singleton keeps
    this module free of a back-dependency on either caller (#12656).
    """
    try:
        queue = await queue_getter()
        result = await queue.submit_task(task_type, data)

        if result.get("fallback") or not result.get("success"):
            logger.info("NPU processing failed, using fallback for %s", task_type)
            return await fallback_func()

        return result
    except Exception as e:
        # Issue #699: NPU is optional, fallback is expected - log at DEBUG
        logger.debug("NPU processing unavailable for %s, using fallback: %s", task_type, e)
        return await fallback_func()
