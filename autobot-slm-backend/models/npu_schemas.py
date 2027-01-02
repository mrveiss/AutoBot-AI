# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""NPU worker schemas (Issue #255 - NPU Fleet Integration).

Extracted verbatim from models/schemas.py, which sat at exactly its recorded
size ceiling (2335/2335). ``scripts/python_file_size_known_large.py`` says that
mapping ONLY SHRINKS -- "never add an entry to make a new file pass; split the
file instead" -- so the NPU block, which is self-contained and referenced
nowhere else in schemas.py, moves out whole. Pure move: no behaviour change.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Dict, List

from pydantic import BaseModel, Field

from autobot_shared.ssot_constants import RetryConfig


class NPUDeviceType(str, Enum):
    """NPU device type enumeration."""

    INTEL_NPU = "intel-npu"
    NVIDIA_GPU = "nvidia-gpu"
    AMD_GPU = "amd-gpu"
    UNKNOWN = "unknown"


class NPULoadBalancingStrategy(str, Enum):
    """NPU load balancing strategy enumeration."""

    ROUND_ROBIN = "round-robin"
    LEAST_LOADED = "least-loaded"
    MODEL_AFFINITY = "model-affinity"


class NPUCapabilities(BaseModel):
    """What a worker said about its hardware; None is what it did not report (#24126)."""

    models: List[str] = Field(default_factory=list)
    max_concurrent: int | None = Field(default=None, alias="maxConcurrent")
    memory_gb: float | None = Field(default=None, alias="memoryGB")
    device_type: str = Field(default="unknown", alias="deviceType")
    npu_available: bool | None = Field(default=None, alias="npuAvailable")
    utilization: float | None = None
    # Empty: the worker takes no task. None: it sends no list, so this is not known (#24465).
    task_types: List[str] | None = Field(default=None, alias="taskTypes")

    model_config = {"populate_by_name": True}


class NPUNodeStatusResponse(BaseModel):
    """NPU node status response."""

    node_id: str
    capabilities: NPUCapabilities | None = None
    loaded_models: List[str] = Field(default_factory=list, alias="loadedModels")
    queue_depth: int | None = Field(default=None, alias="queueDepth")
    last_health_check: datetime | None = Field(None, alias="lastHealthCheck")
    detection_status: str = Field(default="pending", alias="detectionStatus")
    detection_error: str | None = Field(None, alias="detectionError")

    model_config = {"populate_by_name": True}


class NPULoadBalancingConfig(BaseModel):
    """NPU load balancing configuration."""

    strategy: str = "round-robin"
    model_affinity: Dict[str, List[str]] = Field(default_factory=dict, alias="modelAffinity")

    model_config = {"populate_by_name": True}


class NPUModelInfo(BaseModel):
    """NPU model information."""

    name: str
    size_mb: float = Field(default=0.0)
    loaded: bool = False
    inference_time_ms: float | None = None
    total_requests: int = 0


class NPUNodeListResponse(BaseModel):
    """List of NPU nodes with their status."""

    nodes: List[NPUNodeStatusResponse]
    total: int


class NPUDetectionRequest(BaseModel):
    """Request to trigger NPU capability detection."""

    force: bool = Field(default=False, description="Force re-detection")


class NPUDetectionResponse(BaseModel):
    """Response from NPU detection operation."""

    success: bool
    message: str
    node_id: str
    capabilities: NPUCapabilities | None = None


class NPURoleAssignResponse(BaseModel):
    """Response from NPU role assignment."""

    success: bool
    message: str
    node_id: str
    detection_triggered: bool = False


class NPUWorkerMetrics(BaseModel):
    """What one worker measured; None is a figure it did not report, and online says whether it answered (#24126)."""

    node_id: str
    online: bool = False
    utilization: float | None = None
    temperature_celsius: float | None = None
    inference_count: int | None = None
    avg_latency_ms: float | None = None
    throughput_rps: float | None = None
    queue_depth: int | None = None
    memory_used_gb: float | None = None
    memory_total_gb: float | None = None
    uptime_seconds: int | None = None
    error_count: int | None = None
    timestamp: datetime | None = None

    model_config = {"populate_by_name": True}


class NPUFleetMetricsResponse(BaseModel):
    """Sums and averages over the workers that reported the figure; None when none of them did (#24126)."""

    total_nodes: int = 0
    online_nodes: int = 0
    total_inference_count: int | None = None
    avg_utilization: float | None = None
    avg_latency_ms: float | None = None
    total_throughput_rps: float | None = None
    total_queue_depth: int | None = None
    node_metrics: List[NPUWorkerMetrics] = Field(default_factory=list)

    model_config = {"populate_by_name": True}


class NPUWorkerConfig(BaseModel):
    """Configuration for an individual NPU worker."""

    priority: int = Field(default=1, ge=1, le=10)
    weight: int = Field(default=1, ge=1, le=100)
    max_concurrent: int = Field(default=1, ge=1)
    failure_action: str = Field(default="retry")
    max_retries: int = Field(default=RetryConfig.DEFAULT_RETRIES, ge=0, le=10)  # #19730
    assigned_models: List[str] = Field(default_factory=list)

    model_config = {"populate_by_name": True}


class NPUWorkerConfigResponse(BaseModel):
    """Response after updating worker config."""

    success: bool
    message: str
    node_id: str
    config: NPUWorkerConfig
