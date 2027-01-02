# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Worker-node hardware profiler and resource reporter.

Collects CPU, RAM, GPU, and NPU capabilities at startup and exposes
the node profile via REST so the scheduler can route workloads appropriately.
"""

import asyncio
import json
import os
import platform
import sys
import threading
from typing import Any, Dict

import psutil

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.gpu_telemetry import parse_nvidia_value, query_nvidia_gpus
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_subscription import subscription_messages_sync
from constants.threshold_constants import TimingConstants

logger = get_logger(__name__)

# Constants for unit conversions and hardware detection
BYTES_PER_GB = 1024**3  # Bytes to gigabytes conversion
# nvidia-smi fields behind _get_nvidia_smi_details; autobot_shared.gpu_telemetry
# runs the tool and splits its rows (#16289).
_NVIDIA_DETAIL_FIELDS = ("name", "memory.total", "memory.used", "memory.free", "utilization.gpu", "utilization.memory")

from llm_shared.torch_loader import LazyAttr, cuda_available, modules_available

# Conditional torch import for environments without CUDA
# torch is resolved on first use, never at import time (#22946): availability is answered without importing it.
torch = LazyAttr("torch")
TORCH_AVAILABLE = modules_available("torch")
if not TORCH_AVAILABLE:
    logger.warning("PyTorch not available or CUDA libraries missing")

from autobot_shared.redis_client import get_redis_client

# Import the centralized ConfigManager and Redis client utility.
# NOTE: must be `config_manager` (config/manager.py's ConfigManager, backed by
# config.yaml + defaults.py), NOT `config` (autobot_shared.ssot_config's
# AutoBotConfig proxy). The two are different objects: `config` only supports
# attribute-style access (e.g. config.redis_host); `get_nested()` dotted-path
# lookups below require `config_manager`. Using `config` here previously raised
# AttributeError: 'AutoBotConfig' object has no attribute 'get_nested' (#11971).
from config import config_manager
from events.bus import PersistStrategy, publish_event
from knowledge_factory import resolve_knowledge_base_async
from security_layer import SecurityLayer
from services.llm_service import get_llm_service
from system_integration import SystemIntegration
from task_handlers import TaskExecutor

# Conditional import for GUIController based on OS.
# Issue #11970: this gate was inverted. AutoBot's desktop-automation stack
# (Xvfb/Xtigervnc + pyautogui, see api/vnc_manager.py, gui_controller.py's
# CANONICAL_DISPLAY) is Linux-only — the real controller must run on Linux.
# Non-Linux dev machines have neither the VNC/X server nor pyautogui's
# Linux-specific backend available, so they get the no-op dummy.
#
# Headless Linux nodes (self-hosted CI runners, non-desktop worker VMs) have
# no DISPLAY env var, or a stale one pointing at a not-yet-started X server
# (real CI installs pyautogui via requirements-ci/automation.txt but never
# sets DISPLAY/starts Xvfb). pyautogui's mouseinfo submodule hard-raises at
# IMPORT time in either case -- verified: KeyError('DISPLAY') when unset,
# Xlib.error.DisplayConnectionError when set but unreachable. Same class of
# startup race already guarded at runtime in gui_controller.py's __init__
# (Issue #11579's pyautogui.size() guard); broad except here matches that
# precedent since the exact Xlib/X11 failure surface is environment-dependent
# and unbounded. Fall back to the dummy controller rather than crashing
# worker startup/import-smoke -- exactly the "headless or server environment
# without a display" case gui_controller_dummy.py's own docstring covers.
if sys.platform.startswith("linux"):
    try:
        from gui_controller import GUIController

        GUI_AUTOMATION_SUPPORTED = True
    except Exception as e:  # noqa: BLE001 - see comment above; unbounded Xlib/X11 import-time surface
        logger.warning("Real GUIController unavailable on this Linux node (%s); using dummy.", e)
        from gui_controller_dummy import DummyGUIController as GUIController

        GUI_AUTOMATION_SUPPORTED = False
else:
    from gui_controller_dummy import DummyGUIController as GUIController

    GUI_AUTOMATION_SUPPORTED = False


class WorkerNode:
    def __init__(self):
        """
        Initialize a worker node with task execution capabilities.

        Sets up task transport (Redis or local), initializes core modules
        (LLM, knowledge base, GUI, system integration, security), and
        creates the task executor using the Strategy Pattern.
        """
        self.worker_id = f"worker_{os.getpid()}"

        self.task_transport_type = config_manager.get_nested("task_transport.type", "local")
        self.redis_client = None
        if self.task_transport_type == "redis":
            # Use centralized Redis client utility
            self.redis_client = get_redis_client(async_client=False)
            if self.redis_client:
                logger.info("Worker connected to Redis via centralized utility")
            else:
                logger.error("Worker failed to get Redis client from centralized utility")
        else:
            logger.info("Worker node configured for local task transport. " "No Redis connection.")

        # Initialize modules that worker might need for task execution
        # #6983: migrated from LLMInterface to LLMService (#3185 missed this caller)
        self.llm_service = get_llm_service()
        # #18122: resolved lazily from the canonical instance (see resolve_knowledge_base)
        self.knowledge_base = None
        self.gui_controller = GUIController()
        self.system_integration = SystemIntegration()
        self.security_layer = SecurityLayer()

        # Initialize the task executor with Strategy Pattern
        self.task_executor = TaskExecutor(self)

    async def resolve_knowledge_base(self):
        """Return the canonical KnowledgeBase (an injected one wins); raise while it is unavailable."""
        return await resolve_knowledge_base_async(self.knowledge_base)

    def detect_capabilities(self) -> Dict[str, Any]:
        """Detects and returns hardware and software capabilities."""
        capabilities = self._get_basic_system_info()
        capabilities.update(self._detect_gpu_capabilities())
        capabilities.update(self._detect_openvino_capabilities())
        capabilities.update(self._detect_onnx_capabilities())
        capabilities.update(self._detect_llm_backends())
        return capabilities

    def get_system_capabilities(self) -> Dict[str, Any]:
        """Alias for detect_capabilities() - for backward compatibility."""
        return self.detect_capabilities()

    def _get_basic_system_info(self) -> Dict[str, Any]:
        """Get basic system information."""
        return {
            "worker_id": self.worker_id,
            "os": platform.system(),
            "os_release": platform.release(),
            "architecture": platform.machine(),
            "cpu": {
                "count": psutil.cpu_count(logical=True),
                "physical_count": psutil.cpu_count(logical=False),
                "usage_percent": psutil.cpu_percent(interval=1),
                "freq_mhz": psutil.cpu_freq().current if psutil.cpu_freq() else "N/A",
            },
            "ram": {
                "total_gb": round(psutil.virtual_memory().total / BYTES_PER_GB, 2),
                "available_gb": round(psutil.virtual_memory().available / BYTES_PER_GB, 2),
                "usage_percent": psutil.virtual_memory().percent,
            },
            "kb_supported": True,
            "gui_automation_supported": GUI_AUTOMATION_SUPPORTED,
        }

    def _detect_gpu_capabilities(self) -> Dict[str, Any]:
        """Detect GPU and CUDA capabilities."""
        gpu_info = {
            "gpu": {
                "cuda_available": cuda_available(),
                "cuda_devices": [],
            }
        }

        if gpu_info["gpu"]["cuda_available"] and TORCH_AVAILABLE:
            gpu_info["gpu"]["cuda_devices"] = self._get_cuda_device_info()
            nvidia_details = self._get_nvidia_smi_details()
            if nvidia_details:
                gpu_info["gpu"]["nvidia_smi_details"] = nvidia_details

        return gpu_info

    def _get_cuda_device_info(self) -> list:
        """Get CUDA device information."""
        devices = []
        for i in range(torch.cuda.device_count()):
            devices.append(
                {
                    "name": torch.cuda.get_device_name(i),
                    "memory_gb": round(
                        torch.cuda.get_device_properties(i).total_memory / BYTES_PER_GB,
                        2,
                    ),
                }
            )
        return devices

    def _get_nvidia_smi_details(self) -> list:
        """Get detailed GPU information using nvidia-smi, one entry per GPU.

        #16289: autobot_shared.gpu_telemetry runs the tool and splits its rows. A
        GPU with a value the tool could not read is skipped -- the old int() of
        "[N/A]" raised out of this method instead.
        """
        details = []
        for row in query_nvidia_gpus(_NVIDIA_DETAIL_FIELDS) or []:
            values = [parse_nvidia_value(row[field]) for field in _NVIDIA_DETAIL_FIELDS[1:]]
            if any(value is None for value in values):
                continue
            total, used, free, gpu_util, mem_util = (int(value) for value in values)
            details.append(
                {
                    "name": row["name"],
                    "memory_total_mb": total,
                    "memory_used_mb": used,
                    "memory_free_mb": free,
                    "gpu_util_percent": gpu_util,
                    "mem_util_percent": mem_util,
                }
            )
        return details

    def _detect_openvino_capabilities(self) -> Dict[str, Any]:
        """Detect OpenVINO capabilities."""
        try:
            from openvino.runtime import Core

            core = Core()
            available_devices = core.available_devices

            npu_devices = [d for d in available_devices if "NPU" in d]
            gpu_devices = [d for d in available_devices if "GPU" in d]

            if npu_devices:
                logger.info("NPU acceleration available: %s", npu_devices)
            if gpu_devices:
                logger.info("OpenVINO GPU acceleration available: %s", gpu_devices)

            return {
                "openvino_available": True,
                "openvino_devices": available_devices,
                "openvino_npu_available": len(npu_devices) > 0,
                "openvino_gpu_available": len(gpu_devices) > 0,
                "openvino_npu_devices": npu_devices,
                "openvino_gpu_devices": gpu_devices,
            }
        except ImportError:
            return {"openvino_available": False}
        except Exception as e:
            logger.warning("OpenVINO detection error: %s", e)
            return {"openvino_available": False}

    def _detect_onnx_capabilities(self) -> Dict[str, Any]:
        """Detect ONNX runtime capabilities."""
        try:
            import onnxruntime as rt

            return {
                "onnxruntime_available": True,
                "onnxruntime_providers": rt.get_available_providers(),
            }
        except ImportError:
            return {"onnxruntime_available": False}

    def _detect_llm_backends(self) -> Dict[str, Any]:
        """Detect available LLM backends."""
        backends = ["ollama"]

        # #6983: post-LLMService migration, openai_api_key is no longer exposed on the
        # service surface. Read from config directly — same effective check.
        if config_manager.get_nested("llm_config.openai.api_key"):
            backends.append("openai")
        if config_manager.get_nested("llm_config.transformers.model_path"):
            backends.append("transformers")

        return {"llm_backends_supported": backends}

    async def report_capabilities(self):
        """
        Report worker capabilities to orchestrator via Redis or event system.

        Publishes detected capabilities (LLM backends, features) to allow
        the orchestrator to assign appropriate tasks to this worker.
        """
        capabilities = self.detect_capabilities()
        if self.redis_client:
            channel = "worker_capabilities"
            # Issue #361 - avoid blocking
            await asyncio.to_thread(self.redis_client.publish, channel, json.dumps(capabilities))
            logger.info("Worker capabilities reported to Redis channel '%s'.", channel)
        else:
            logger.debug("Worker capabilities detected (local mode): %s", capabilities)
            await publish_event("global", "worker_capability_report", capabilities, persist=PersistStrategy.BOTH)

    def _validate_user_role(self, task_type: str, task_id: str, user_role: str | None) -> Dict[str, Any] | None:
        """Validate that user_role is provided for task execution.

        Args:
            task_type: Type of task being executed
            task_id: Unique identifier for the task
            user_role: Role of user requesting task execution

        Returns:
            Error dict if validation fails, None if valid. Issue #620.
        """
        if user_role:
            return None
        self.security_layer.audit_log(
            f"execute_task_{task_type}",
            "unknown",
            "denied",
            {"task_id": task_id, "reason": "no_user_role_provided"},
        )
        return {
            "status": "error",
            "message": "Task rejected: user_role is required but not provided.",
        }

    def _check_task_permission(
        self,
        task_type: str,
        task_id: str,
        task_payload: Dict[str, Any],
        user_role: str,
    ) -> Dict[str, Any] | None:
        """Check if user has permission to execute the task type.

        Args:
            task_type: Type of task being executed
            task_id: Unique identifier for the task
            task_payload: Full task payload for audit logging
            user_role: Role of user requesting task execution

        Returns:
            Error dict if permission denied, None if allowed. Issue #620.
        """
        if self.security_layer.check_permission(user_role, f"allow_{task_type}"):
            return None
        self.security_layer.audit_log(
            f"execute_task_{task_type}",
            user_role,
            "denied",
            {
                "task_id": task_id,
                "payload": task_payload,
                "reason": "permission_denied",
            },
        )
        return {
            "status": "error",
            "message": (f"Permission denied for role '{user_role}' to execute " f"task type '{task_type}'."),
        }

    async def execute_task(self, task_payload: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a task using the Strategy Pattern for clean delegation.

        This method delegates to specialized task handlers via TaskExecutor
        after validating user role and permissions.

        Args:
            task_payload: Task data including type and parameters

        Returns:
            Dict with status, message, and any result data
        """
        task_type = task_payload.get("type")
        task_id = task_payload.get("task_id", "N/A")
        user_role = task_payload.get("user_role")

        # Validate user role (Issue #744: no guest fallback for security)
        role_error = self._validate_user_role(task_type, task_id, user_role)
        if role_error:
            return role_error

        # Check task permission
        perm_error = self._check_task_permission(task_type, task_id, task_payload, user_role)
        if perm_error:
            return perm_error

        await self._publish_task_start(task_id, task_type, user_role)

        # Delegate to TaskExecutor - Strategy Pattern dispatch
        result = await self.task_executor.execute(task_payload, user_role, task_id)

        await self._publish_task_completion(task_id, result)
        return result

    async def _publish_task_start(self, task_id: str, task_type: str, user_role: str) -> None:
        """Publish task start event and log execution start. Issue #620."""
        await publish_event(
            "global",
            "worker_task_start",
            {"worker_id": self.worker_id, "task_id": task_id, "type": task_type},
            persist=PersistStrategy.BOTH,
        )
        logger.info(
            "Worker %s executing task %s of type '%s' for role '%s'",
            self.worker_id,
            task_id,
            task_type,
            user_role,
        )

    async def _publish_task_completion(self, task_id: str, result: Dict[str, Any]) -> None:
        """Publish task completion event and log result. Issue #620."""
        await publish_event(
            "global",
            "worker_task_end",
            {"worker_id": self.worker_id, "task_id": task_id, "result": result},
            persist=PersistStrategy.BOTH,
        )
        logger.info(
            "Worker %s finished task %s with status: %s",
            self.worker_id,
            task_id,
            result["status"],
        )

    async def listen_for_tasks(self):
        """
        Listen for tasks from orchestrator and process them asynchronously.

        In Redis mode (legacy and unreachable, #17290): subscribes to ``LEGACY_TASK_CHANNEL``.
        Nothing publishes to it and nothing calls ``start()``; live dispatch goes through Celery.

        In local mode: Runs indefinitely without external task listening.
        """
        if self.redis_client:
            await self._listen_on_redis()
        else:
            logger.info(f"Worker {self.worker_id} running in local task execution mode. " "No external task listening.")
            while True:
                await asyncio.sleep(TimingConstants.ERROR_RECOVERY_DELAY * 2)

    async def _listen_on_redis(self):
        """Take tasks from the legacy channel; each blocking step runs in a thread."""
        pubsub = self.redis_client.pubsub()
        stop = threading.Event()  # a cancelled await leaves its thread waiting; this ends that wait
        messages = subscription_messages_sync(pubsub, stopped=stop.is_set)
        step = asyncio.ensure_future(asyncio.to_thread(pubsub.subscribe, LEGACY_TASK_CHANNEL))
        try:
            await asyncio.shield(step)
            logger.warning(
                "Worker %s subscribed to the legacy channel '%s'; nothing publishes to it, so no task will arrive",
                self.worker_id,
                LEGACY_TASK_CHANNEL,
            )
            while True:
                step = asyncio.ensure_future(asyncio.to_thread(next, messages, None))
                if (message := await asyncio.shield(step)) is None:
                    return
                if message["type"] == "message":
                    task_payload = json.loads(message["data"])
                    task_id = task_payload.get("task_id", "N/A")
                    logger.info("Worker %s received task: %s", self.worker_id, task_id)
                    fire_and_forget(self._process_and_respond(task_payload), name="worker-task-process")
        finally:
            stop.set()
            closing = self._close_after_step(pubsub, step)
            await asyncio.shield(fire_and_forget(closing, name="worker-legacy-listener-close"))

    @staticmethod
    async def _close_after_step(pubsub, step):
        """Close only after the thread of *step* has ended; one more cancel of the listener does not stop this."""
        await asyncio.gather(step, return_exceptions=True)
        await asyncio.to_thread(pubsub.close)

    async def _process_and_respond(self, task_payload: Dict[str, Any]):
        """
        Process a task and publish the result back to orchestrator.

        Args:
            task_payload: Task data including type, task_id, and parameters
        """
        task_id = task_payload.get("task_id", "N/A")
        result = await self.execute_task(task_payload)

        if self.redis_client:
            response_channel = f"worker_results_{task_id}"
            # Issue #361 - avoid blocking
            await asyncio.to_thread(self.redis_client.publish, response_channel, json.dumps(result))
            logger.debug(f"Worker {self.worker_id} sent result for task {task_id} to " f"'{response_channel}'.")
        else:
            pass

    async def start(self):
        """
        Start the worker node: report capabilities and begin listening for tasks.

        This is the main entry point for the worker node lifecycle.
        """
        logger.info("Worker Node %s starting...", self.worker_id)
        await self.report_capabilities()
        await self.listen_for_tasks()


#: Legacy Redis task channel (#17290). Nothing in this codebase publishes to it; live dispatch is Celery.
LEGACY_TASK_CHANNEL = "orchestrator_tasks"
