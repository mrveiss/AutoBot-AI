# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Hardware Acceleration Manager for AutoBot Multi-Agent Architecture.

Manages hardware acceleration with priority: NPU > GPU > CPU
Optimizes model execution across different hardware targets.
"""

import os
import platform
from typing import Any, Callable, Dict, List

import psutil

from autobot_shared.gpu_telemetry import parse_nvidia_value, query_nvidia_gpus
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.singleton_factory import lazy_singleton
from utils.hardware_presence import Accelerator, detected_gpus, usable_npus

logger = get_logger(__name__)

# nvidia-smi fields behind get_device_status's per-GPU load. #16280: parsed by
# autobot_shared.gpu_telemetry, the one nvidia-smi parser.
_GPU_STATUS_FIELDS = ("utilization.gpu", "memory.used", "memory.total")


def _gpu_status_devices(rows: list[Dict[str, str]]) -> Dict[str, Dict[str, Any]]:
    """Per-GPU load from nvidia-smi rows, keyed gpu_N (Issue #315: extracted).

    A GPU whose values the tool could not read is left out, as before.
    """
    devices = {}
    for i, row in enumerate(rows):
        util, used, total = (parse_nvidia_value(row[field]) for field in _GPU_STATUS_FIELDS)
        if util is None or used is None or not total:
            continue
        devices[f"gpu_{i}"] = {
            "utilization": int(util),
            "memory_used_mb": int(used),
            "memory_total_mb": int(total),
            "memory_percent": (used / total) * 100,
            "status": "optimal" if util < 80 else "high_load",
        }
    return devices


# #6755 round 3: ``AccelerationType`` was a duplicate of
# ``ai_hardware_accelerator.HardwareDevice`` (Jaccard 1.0 — same
# NPU/GPU/CPU values, just different class name). Re-export the canonical
# type so the two surfaces stay in sync. ``AccelerationType.NPU`` etc.
# at call sites continue to work unchanged because ``AccelerationType``
# IS ``HardwareDevice`` after this re-export.
from ai_hardware_accelerator import HardwareDevice as AccelerationType  # noqa: E402


class HardwareAccelerationManager:
    """Manages hardware acceleration configuration and device selection."""

    def __init__(self):
        """Initialize hardware acceleration manager."""
        self.available_devices = {}
        self.device_priorities = [
            AccelerationType.NPU,
            AccelerationType.GPU,
            AccelerationType.CPU,
        ]
        self.current_config = {}
        self.npu_available = False
        self.gpu_available = False
        self.detection_failed = set()
        self.cpu_cores = psutil.cpu_count()

        # Initialize device detection
        self._detect_available_hardware()
        self._configure_device_priorities()

        logger.info("Hardware Acceleration Manager initialized")
        logger.info("Available devices: %s", list(self.available_devices.keys()))

    def _detect_available_hardware(self):
        """Detect available hardware acceleration options."""
        npus = self._detect(AccelerationType.NPU, usable_npus)
        self.npu_available = bool(npus)
        if npus:
            self.available_devices[AccelerationType.NPU] = self._get_npu_info(npus)

        gpus = self._detect(AccelerationType.GPU, detected_gpus)
        self.gpu_available = bool(gpus)
        if gpus:
            self.available_devices[AccelerationType.GPU] = self._get_gpu_info(gpus)

        # CPU is always available
        self.available_devices[AccelerationType.CPU] = self._get_cpu_info()

        logger.info(
            f"Hardware detection complete - NPU: {self.npu_available}, " f"GPU: {self.gpu_available}, CPU: Available"
        )

    def _detect(self, kind: AccelerationType, detect: Callable[[], List[Accelerator]]) -> List[Accelerator]:
        """The devices of one kind. A failure is noted, so that it is not reported as "absent" (#22160)."""
        try:
            return detect()
        except Exception as e:
            logger.error("%s detection error: %s", kind.value, describe_failure(e))
            self.detection_failed.add(kind)
            return []

    def _get_npu_info(self, npus: List[Accelerator]) -> Dict[str, Any]:
        """Get NPU information."""
        return {
            "type": "NPU",
            "available": True,
            "recommended_models": ["1b", "3b"],  # NPU optimized for smaller models
            "memory_efficient": True,
            "power_efficient": True,
            "devices": [npu.label for npu in npus if npu.label],
            "openvino_support": True,
        }

    def _get_gpu_info(self, gpus: List[Accelerator]) -> Dict[str, Any]:
        """Get GPU information (Issue #315 - refactored depth 5 to 3)."""
        return {
            "type": "GPU",
            "available": True,
            "recommended_models": ["3b", "7b"],
            "memory_efficient": False,
            "power_efficient": False,
            "name": gpus[0].name,
            "devices": [gpu.label for gpu in gpus if gpu.label],
            "vendor": gpus[0].vendor,
        }

    def _get_cpu_info(self) -> Dict[str, Any]:
        """Get CPU information."""
        try:
            cpu_info = {
                "type": "CPU",
                "available": True,
                "cores": self.cpu_cores,
                "threads": psutil.cpu_count(logical=True),
                "recommended_models": [
                    "1b",
                    "3b",
                    "tiny",
                ],  # CPU suitable for all models
                "memory_efficient": True,
                "power_efficient": True,
                "architecture": platform.machine(),
                "processor": platform.processor(),
            }

            # Get more detailed CPU info if available
            try:
                with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
                    cpuinfo = f.read()
                    if "model name" in cpuinfo:
                        model_line = [line for line in cpuinfo.split("\n") if "model name" in line][0]
                        cpu_info["model"] = model_line.split(":")[1].strip()
            except (FileNotFoundError, IndexError) as e:
                logger.debug("Detailed CPU info not available: %s", e)

            return cpu_info

        except Exception as e:
            logger.error("CPU info gathering error: %s", e)
            return {"type": "CPU", "available": True, "cores": self.cpu_cores}

    def _configure_device_priorities(self):
        """Configure device priorities based on availability."""
        self.current_config = {
            "priority_order": [],
            "device_assignments": {},
            "fallback_chain": [],
        }

        # Build priority order based on availability
        for device_type in self.device_priorities:
            if device_type in self.available_devices:
                self.current_config["priority_order"].append(device_type)

        # Configure agent-specific device assignments
        self._configure_agent_device_assignments()

        # Build fallback chain
        self.current_config["fallback_chain"] = self.current_config["priority_order"].copy()

    def _configure_agent_device_assignments(self):
        """Configure optimal device assignments for each agent type."""
        assignments = {}

        # NPU optimal assignments (if available)
        if self.npu_available:
            # NPU excels at small, efficient models
            assignments["chat"] = AccelerationType.NPU
            assignments["knowledge_retrieval"] = AccelerationType.NPU
            assignments["system_commands"] = AccelerationType.NPU

        # GPU assignments (if available)
        if self.gpu_available:
            # GPU good for larger models requiring parallel processing
            assignments["rag"] = AccelerationType.GPU
            assignments["orchestrator"] = AccelerationType.GPU
            assignments["research"] = AccelerationType.GPU

        # CPU fallback assignments
        if not self.npu_available:
            # CPU handles small models when NPU unavailable
            assignments["chat"] = AccelerationType.CPU
            assignments["knowledge_retrieval"] = AccelerationType.CPU
            assignments["system_commands"] = AccelerationType.CPU

        if not self.gpu_available:
            # CPU handles larger models when GPU unavailable
            assignments["rag"] = AccelerationType.CPU
            assignments["orchestrator"] = AccelerationType.CPU
            assignments["research"] = AccelerationType.CPU

        self.current_config["device_assignments"] = assignments

    def get_optimal_device_for_agent(self, agent_type: str) -> AccelerationType:
        """
        Get the optimal device type for a specific agent.

        Args:
            agent_type: Type of agent (chat, rag, orchestrator, etc.)

        Returns:
            AccelerationType: Optimal device type for the agent
        """
        # Check configured assignment
        if agent_type in self.current_config["device_assignments"]:
            return self.current_config["device_assignments"][agent_type]

        # Default priority chain
        for device_type in self.current_config["priority_order"]:
            return device_type

        # Final fallback
        return AccelerationType.CPU

    def _apply_npu_config(self, config: Dict[str, Any]) -> None:
        """
        Apply NPU-specific Ollama configuration.

        Args:
            config: Configuration dict to update in-place. Issue #620.
        """
        config["ollama_options"].update(
            {
                "numa": False,  # NPU doesn't use NUMA
                "num_thread": 1,  # NPU uses specialized threads
            }
        )
        config["environment_vars"].update({"OLLAMA_DEVICE": "npu", "OPENVINO_DEVICE": "NPU"})

    def _apply_gpu_config(self, config: Dict[str, Any]) -> None:
        """
        Apply GPU-specific Ollama configuration.

        Args:
            config: Configuration dict to update in-place. Issue #620.
        """
        config["ollama_options"].update(
            {
                "numa": False,
                "num_gpu": 1,  # Use one GPU
            }
        )
        config["environment_vars"].update({"OLLAMA_DEVICE": "gpu", "CUDA_VISIBLE_DEVICES": "0"})

    def _apply_cpu_config(self, config: Dict[str, Any]) -> None:
        """
        Apply CPU-specific Ollama configuration optimized for efficiency.

        Args:
            config: Configuration dict to update in-place. Issue #620.
        """
        optimal_threads = min(self.cpu_cores, 4)  # Don't use all cores
        config["ollama_options"].update(
            {
                "numa": True,
                "num_thread": optimal_threads,
            }
        )
        config["environment_vars"].update({"OLLAMA_DEVICE": "cpu", "OMP_NUM_THREADS": str(optimal_threads)})

    def get_ollama_device_config(self, agent_type: str) -> Dict[str, Any]:
        """
        Get Ollama-specific device configuration for an agent.

        Args:
            agent_type: Type of agent

        Returns:
            Dict containing Ollama device configuration. Issue #620.
        """
        optimal_device = self.get_optimal_device_for_agent(agent_type)

        config = {
            "device_type": optimal_device.value,
            "ollama_options": {},
            "environment_vars": {},
        }

        if optimal_device == AccelerationType.NPU:
            self._apply_npu_config(config)
        elif optimal_device == AccelerationType.GPU:
            self._apply_gpu_config(config)
        else:  # CPU
            self._apply_cpu_config(config)

        return config

    def _build_current_setup_summary(self) -> Dict[str, Any]:
        """
        Build current hardware setup summary.

        Returns:
            Dict with current hardware configuration. Issue #620.
        """
        return {
            "npu_available": self.npu_available,
            "gpu_available": self.gpu_available,
            "cpu_cores": self.cpu_cores,
            "priority_order": [d.value for d in self.current_config["priority_order"]],
        }

    def _generate_hardware_optimizations(self) -> list:
        """
        Generate hardware optimization recommendations based on current setup.

        Returns:
            List of optimization suggestions. Issue #620.
        """
        optimizations = []
        if not self.npu_available:
            optimizations.append("Consider Intel NPU for efficient small model execution (1B models)")
        if not self.gpu_available:
            optimizations.append("Consider GPU for faster large model execution (3B+ models)")
        if self.cpu_cores < 8:
            optimizations.append("Consider upgrading to 8+ CPU cores for better multi-agent performance")
        return optimizations

    def _generate_performance_tips(self) -> list:
        """
        Generate performance tips based on available hardware.

        Returns:
            List of performance tips. Issue #620.
        """
        tips = []
        if self.npu_available:
            tips.append("NPU excels at 1B models - use for Chat, Knowledge Retrieval, " "System Commands agents")
        if self.gpu_available:
            tips.append("GPU optimal for 3B models - use for RAG, Orchestrator, Research agents")
        tips.extend(
            [
                "Reserve CPU for Redis, system operations, and fallback processing",
                "Monitor hardware utilization and adjust agent distribution as needed",
                "Use quantized models (q4_K_M) for optimal hardware efficiency",
            ]
        )
        return tips

    def get_hardware_recommendations(self) -> Dict[str, Any]:
        """
        Get hardware optimization recommendations.

        Returns:
            Dict with current setup, optimizations, agent assignments,
            and performance tips. Issue #620.
        """
        return {
            "current_setup": self._build_current_setup_summary(),
            "optimizations": self._generate_hardware_optimizations(),
            "agent_assignments": self.current_config["device_assignments"],
            "performance_tips": self._generate_performance_tips(),
        }

    def configure_system_environment(self):
        """Configure system environment variables for optimal hardware usage."""
        try:
            # Set environment variables for the current process
            env_vars = {}

            # NPU configuration
            if self.npu_available:
                env_vars.update(
                    {
                        "OPENVINO_DEVICE_PRIORITIES": "NPU,GPU,CPU",
                        "INTEL_NPU_ENABLED": "1",
                    }
                )

            # GPU configuration
            if self.gpu_available:
                env_vars.update(
                    {
                        "CUDA_DEVICE_ORDER": "PCI_BUS_ID",
                        "GPU_MAX_HEAP_SIZE": "100",
                        "GPU_USE_SYNC_OBJECTS": "1",
                    }
                )

            # CPU configuration
            cpu_threads = min(self.cpu_cores, 4)  # Reserve cores for system
            env_vars.update(
                {
                    "OMP_NUM_THREADS": str(cpu_threads),
                    "MKL_NUM_THREADS": str(cpu_threads),
                    "OPENBLAS_NUM_THREADS": str(cpu_threads),
                }
            )

            # Applied to this process only; nothing is saved (#23728)
            for key, value in env_vars.items():
                os.environ[key] = value  # ssot-config-exempt: runtime env mutation for hardware optimization
                logger.debug("Set %s=%s", key, value)

            logger.info("System environment configured for hardware optimization")

        except Exception as e:
            logger.error("Failed to configure system environment: %s", e)

    def update_priorities(self, priority_order: list) -> None:
        """Apply a new hardware priority ordering (issue #3288).

        Args:
            priority_order: Ordered list of acceleration type values, e.g.
                ``["gpu", "npu", "cpu"]``.  Must be a permutation of all three
                ``AccelerationType`` values.

        Raises:
            ValueError: If the list is not a valid permutation of npu/gpu/cpu.
        """
        valid_values = {t.value for t in AccelerationType}
        given = set(priority_order)
        if given != valid_values or len(priority_order) != len(valid_values):
            raise ValueError(
                f"priority_order must be a permutation of {sorted(valid_values)}, " f"got {priority_order}"
            )

        self.device_priorities = [AccelerationType(v) for v in priority_order]
        self._configure_device_priorities()
        logger.info("Hardware priority updated to: %s", priority_order)

    def get_device_status(self) -> Dict[str, Any]:
        """Get current device status and utilization."""
        status = {"timestamp": psutil.boot_time(), "devices": {}, "recommendations": []}

        # CPU status
        cpu_percent = psutil.cpu_percent(interval=1)
        memory = psutil.virtual_memory()

        status["devices"]["cpu"] = {
            "utilization": cpu_percent,
            "memory_percent": memory.percent,
            "available_memory_gb": memory.available / (1024**3),
            "cores": self.cpu_cores,
            "status": "optimal" if cpu_percent < 80 else "high_load",
        }

        # Add GPU status if available (Issue #315: uses helper for parsing)
        if self.gpu_available:
            rows = query_nvidia_gpus(_GPU_STATUS_FIELDS)
            if rows is None:
                status["devices"]["gpu"] = {"status": "unknown"}
            else:
                status["devices"].update(_gpu_status_devices(rows))

        # Add NPU status if available
        if self.npu_available:
            status["devices"]["npu"] = {
                "status": "available",
                "utilization": "unknown",  # NPU utilization tracking not standardized
                "power_efficient": True,
            }

        return status


get_hardware_acceleration_manager = lazy_singleton(HardwareAccelerationManager)
