# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Threshold and Timing Constants for AutoBot

MIGRATION (Issue #GH7440):
    This module re-exports from autobot_shared.ssot_constants for backward compatibility.
    Import directly from autobot_shared.ssot_constants for new code.
"""

from autobot_shared.backoff import exponential_backoff_delay  # noqa: F401 -- moved out (#23428)
from autobot_shared.ssot_constants import (  # noqa: F401,F403
    AgentThresholds,
    AnalyticsConfig,
    BatchConfig,
    CacheSizeDefaults,
    CategoryDefaults,
    CircuitBreakerDefaults,
    ComputerVisionThresholds,
    FileWatcherConfig,
    HardwareAcceleratorConfig,
    KnowledgeSyncConfig,
    LLMDefaults,
    ProtocolDefaults,
    QueryDefaults,
    ResourceThresholds,
    RetryConfig,
    SecurityThresholds,
    ServiceDiscoveryConfig,
    StringParsingConstants,
    TimingConstants,
    VoiceRecognitionConfig,
    WorkflowConfig,
    WorkflowThresholds,
    WorkStealingConfig,
)
