# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""OrchestratorConfig — extracted from orchestrator.py (#5060)."""

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config

logger = get_logger(__name__)


class OrchestratorConfig:
    """Configuration for the Orchestrator."""

    def __init__(self, config_manager):
        self.config_manager = config_manager
        self._load_config()

    def _load_config(self):
        llm_config = self.config_manager.get_llm_config()
        # #15502: the source-of-truth tier map is the only model authority; the planner's tier is
        # config.llm.planning_model (AUTOBOT_PLANNING_MODEL), not a GUI-selected or settings.json value.
        self.orchestrator_llm_model = config.llm.planning_model
        default_model = llm_config.get("ollama", {}).get("selected_model")
        self.task_llm_model = llm_config.get("task_llm", f"ollama_{default_model}")
        self.ollama_models = llm_config.get("ollama", {}).get("models", {})
        self.phi2_enabled = False

        self.max_parallel_tasks = int(self.config_manager.get_nested("orchestrator.max_parallel_tasks") or 3)
        self.task_timeout = int(self.config_manager.get_nested("orchestrator.task_timeout") or 300)
        retry_attempts = self.config_manager.get_nested("orchestrator.retry_attempts")
        self.retry_attempts = 3 if retry_attempts in (None, "") else int(retry_attempts)  # 0 means no retries
        self.agent_timeout = int(self.config_manager.get_nested("orchestrator.agent_timeout") or 120)
        self.max_agents = int(self.config_manager.get_nested("orchestrator.max_agents") or 5)
        self.enable_caching = self.config_manager.get_nested("orchestrator.enable_caching", True)
        self.enable_streaming = self.config_manager.get_nested("orchestrator.enable_streaming", True)

        logger.info("Orchestrator configured with model: %s", self.orchestrator_llm_model)
