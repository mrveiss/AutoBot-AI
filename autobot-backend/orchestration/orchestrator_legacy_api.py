# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Deprecated request-handling API extracted from orchestrator.py (#5060).

These methods have no live callers (GH#7423).  They are preserved here as a
mixin so Orchestrator maintains API compatibility without inflating its line
count.
"""

import asyncio
import time
import uuid
import warnings
from typing import Any, Dict

from autobot_shared.logging_manager import get_logger
from autobot_types import TaskComplexity
from constants.threshold_constants import LLMDefaults
from llm_shared.response_failure import response_failed
from orchestration.orchestrator_stubs import classification_payload
from services.llm_default_route import OLLAMA_ONLY
from task_execution_tracker import Priority, TaskType, get_task_tracker

logger = get_logger(__name__)


class _DeprecatedRequestMixin:
    """Mixin providing the deprecated process_user_request API.

    Inherited by Orchestrator for backward compatibility only.
    All methods here have zero live callers as of GH#7423.
    """

    def _start_request_tracking(self, task_id, user_message, priority, context) -> None:
        """Sync helper wrapping the sync task-tracker API (Issue #12101).

        Called from ``process_user_request`` via ``asyncio.to_thread`` — do
        NOT call this directly from a running event loop.
        """
        get_task_tracker().start_task(
            task_id=task_id,
            task_type=TaskType.USER_REQUEST,
            description=user_message[:200],
            priority=Priority(priority.value),
            context=context or {},
        )

    def _update_success_metrics(self, processing_time: float) -> None:
        self.metrics["tasks_completed"] += 1
        self.metrics["total_processing_time"] += processing_time
        self.metrics["average_response_time"] = self.metrics["total_processing_time"] / self.metrics["tasks_completed"]

    async def process_user_request(
        self,
        user_message: str,
        conversation_id: str | None = None,
        mode=None,
        priority=None,
        context: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        """Process user request.

        .. deprecated::
            No live callers exist. Call run_workflow directly (GH#7423).
        """
        from autobot_shared.status_enums import Priority as TaskPriority
        from orchestrator import OrchestrationMode

        if mode is None:
            mode = OrchestrationMode.ENHANCED
        if priority is None:
            priority = TaskPriority.NORMAL

        warnings.warn(
            "process_user_request is deprecated and has no live callers — use run_workflow directly. (GH#7423)",  # noqa: E501
            DeprecationWarning,
            stacklevel=2,
        )
        start_time = time.time()
        task_id = str(uuid.uuid4())
        logger.info("Processing user request %s: %s...", task_id, user_message[:100])

        try:
            # Issue #12101: offload sync SQLite MemoryManager write.
            await asyncio.to_thread(self._start_request_tracking, task_id, user_message, priority, context)
            classification_result = await self._classify_task(user_message)
            target_llm_model = self._select_model_for_task(classification_result)

            if mode == OrchestrationMode.SIMPLE:
                result = await self._process_simple_request(user_message, task_id, target_llm_model)
            else:
                result = await self.run_workflow(user_request=user_message, context=context or {})

            processing_time = time.time() - start_time
            self._update_success_metrics(processing_time)
            # Issue #12101: offload sync SQLite MemoryManager write.
            await asyncio.to_thread(get_task_tracker().complete_task, task_id, result)
            logger.info("✅ Request %s completed in %.2fs", task_id, processing_time)
            return {
                "task_id": task_id,
                "success": True,
                "result": result,
                "processing_time": processing_time,
                "classification": classification_payload(classification_result) if classification_result else None,
                "model_used": target_llm_model,
                "mode": mode.value,
            }
        except Exception as e:
            processing_time = time.time() - start_time
            self.metrics["tasks_failed"] += 1
            # Issue #12101: offload sync SQLite MemoryManager write.
            await asyncio.to_thread(get_task_tracker().fail_task, task_id, str(e))
            logger.error("❌ Request %s failed after %.2fs: %s", task_id, processing_time, e)
            return {
                "task_id": task_id,
                "success": False,
                "error": str(e),
                "processing_time": processing_time,
                "mode": mode.value,
            }

    async def _classify_task(self, user_message: str) -> Any | None:
        if not self.classification_agent:
            return None
        try:
            result = await self.classification_agent.classify_request(user_message)
            logger.info("Task classified: %s complexity", result.complexity.value)
            return result
        except Exception as e:
            logger.warning("Classification failed: %s", e)
            return None

    def _select_model_for_task(self, classification_result: Any | None) -> str:
        if classification_result and classification_result.complexity == TaskComplexity.SIMPLE:
            from config.manager import get_config_manager

            model = get_config_manager().get_default_llm_model()
            logger.info("Using fast model for simple task: %s", model)
            return model
        return self.config.orchestrator_llm_model

    async def _process_simple_request(self, user_message: str, task_id: str, model: str) -> Dict[str, Any]:
        response = await self.llm_service.chat(
            [{"role": "user", "content": user_message}],
            model_name=model,
            provider_name=OLLAMA_ONLY,  # our configured Ollama models (#23730)
            max_tokens=LLMDefaults.ENRICHED_MAX_TOKENS,
        )
        if response_failed(response, what="Orchestrator simple request"):
            raise RuntimeError("LLM call returned an error response")
        return {"type": "simple_response", "content": response.content, "sources": [{"type": "llm", "model": model}]}
