# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The planner model is the source-of-truth planning tier, not a GUI or settings.json value (#15502)."""

from unittest.mock import MagicMock

from autobot_shared.ssot_config import config
from orchestration.orchestrator_config import OrchestratorConfig


def _manager(llm_config: dict, nested: dict | None = None) -> MagicMock:
    manager = MagicMock()
    manager.get_llm_config.return_value = llm_config
    manager.get.side_effect = lambda _key, default=None: default
    manager.get_nested.side_effect = lambda path, default=None: (nested or {}).get(path, default)
    return manager


def test_the_planner_model_is_the_ssot_planning_tier() -> None:
    assert OrchestratorConfig(_manager({})).orchestrator_llm_model == config.llm.planning_model


def test_a_gui_selected_or_settings_model_does_not_drive_planning() -> None:
    llm_config = {"orchestrator_llm": "settings-json-model:1b", "ollama": {"selected_model": "gui-selected:7b"}}
    planner = OrchestratorConfig(_manager(llm_config)).orchestrator_llm_model
    assert planner == config.llm.planning_model
    assert planner not in {"settings-json-model:1b", "gui-selected:7b"}


def test_the_task_model_still_follows_the_configured_task_llm() -> None:
    llm_config = {"task_llm": "ollama_x", "ollama": {"selected_model": "gui-selected:7b"}}
    assert OrchestratorConfig(_manager(llm_config)).task_llm_model == "ollama_x"


def test_configured_limits_reach_the_orchestrator() -> None:
    """#23767: the limits were read with the flat ``get()``, which never finds a dotted key."""
    limits = {"orchestrator.max_parallel_tasks": 7, "orchestrator.enable_streaming": False}
    configured, unset = OrchestratorConfig(_manager({}, limits)), OrchestratorConfig(_manager({}))
    assert (configured.max_parallel_tasks, configured.enable_streaming) == (7, False)
    assert (unset.max_parallel_tasks, unset.enable_streaming) == (3, True)


def test_zero_retries_is_kept() -> None:
    configured = OrchestratorConfig(_manager({}, {"orchestrator.retry_attempts": 0}))
    assert (configured.retry_attempts, OrchestratorConfig(_manager({})).retry_attempts) == (0, 3)
