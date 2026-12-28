# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Per-task defaults for what an ``LLMService`` caller leaves unset (split out of ``llm_service``).

The CHAT entry reads ``config.llm_temperature`` / ``config.llm_top_p`` (env ``AUTOBOT_LLM_TEMPERATURE`` /
``AUTOBOT_LLM_TOP_P``), the same values ``chat_workflow.prompt_window.chat_request_options`` sends (#23428). The table
is built per call, not at import, so a changed setting is seen by the next request. GENERAL reads the same temperature.
"""

from __future__ import annotations

from typing import Any, Dict

from autobot_shared.ssot_config import config
from autobot_shared.ssot_constants import LLMDefaults, ModelConfig
from llm_shared.types import LLMType


def task_type_defaults() -> Dict[str, Dict[str, Any]]:
    """Task type to the sampling and token defaults filled in when the caller leaves them unset."""
    return {
        LLMType.CHAT.value: {
            "temperature": config.llm_temperature,
            "top_p": config.llm_top_p,
            "max_tokens": ModelConfig.DEFAULT_MAX_TOKENS,
        },
        LLMType.RAG.value: {"temperature": 0.2, "max_tokens": LLMDefaults.SYNTHESIS_MAX_TOKENS},
        LLMType.EXTRACTION.value: {"temperature": 0.1, "max_tokens": LLMDefaults.SYNTHESIS_MAX_TOKENS},
        LLMType.CLASSIFICATION.value: {"temperature": 0.1, "max_tokens": LLMDefaults.CONCISE_MAX_TOKENS},
        LLMType.ORCHESTRATOR.value: {"temperature": 0.3, "max_tokens": ModelConfig.DEFAULT_MAX_TOKENS},
        LLMType.TASK.value: {"temperature": 0.5, "max_tokens": LLMDefaults.SYNTHESIS_MAX_TOKENS},
        LLMType.ANALYSIS.value: {"temperature": 0.4, "max_tokens": ModelConfig.DEFAULT_MAX_TOKENS},
        LLMType.GENERAL.value: {"temperature": config.llm_temperature, "max_tokens": LLMDefaults.SYNTHESIS_MAX_TOKENS},
    }


def task_defaults(llm_type: LLMType) -> Dict[str, Any]:
    """The defaults of *llm_type*; an unknown type gets the GENERAL ones."""
    table = task_type_defaults()
    return table.get(llm_type.value, table[LLMType.GENERAL.value])


def apply_task_defaults(
    llm_type: LLMType,
    temperature: float | None,
    max_tokens: int | None,
) -> tuple[float, int | None]:
    """
    Return (temperature, max_tokens) with task-type defaults filled in.

    Explicit caller values always take priority.
    """
    defaults = task_defaults(llm_type)
    resolved_temp = temperature if temperature is not None else defaults["temperature"]
    resolved_tokens = max_tokens if max_tokens is not None else defaults.get("max_tokens")
    return resolved_temp, resolved_tokens


def task_request_kwargs(llm_type: LLMType, caller_kwargs: Dict[str, Any]) -> Dict[str, Any]:
    """The ``LLMRequest`` kwargs: the caller's own, plus the task's ``top_p`` unless the caller set one."""
    top_p = task_defaults(llm_type).get("top_p")
    if top_p is None or "top_p" in caller_kwargs:
        return caller_kwargs
    return {**caller_kwargs, "top_p": top_p}
