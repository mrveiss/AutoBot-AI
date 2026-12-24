# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Chat-graph and ask-human settings, split out of ``ssot_config.LLMConfig`` (#21024, #20846).

``ssot_config.py`` is over the file-size ceiling and may not grow, so these live here and
``LLMConfig`` inherits them: ``config.llm.<name>`` is the single definition. The chat graph
(``chat_workflow/graph.py``) is the canonical loop; ``agent_loop/types.py`` reads the
ask-human defaults from here instead of carrying its own literals.
"""

import logging
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from autobot_shared.logging_once import log_once
from autobot_shared.paths import project_root
from autobot_shared.status_enums import LLMProvider

# stdlib logger on purpose: ssot_config imports this module while it is half-loaded, and
# logging_manager.get_logger reaches the backend `config` package, which imports ssot_config back. That
# cycle aborted `config` mid-import and re-executed it for every later importer (#23026).
logger = logging.getLogger(__name__)

DEFAULT_LLM_PROVIDER = LLMProvider.OLLAMA.value


class ChatGraphSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(project_root() / ".env"), env_file_encoding="utf-8", extra="ignore")

    # Ollama keep_alive sent with chat-model requests (#22809); unset = the server default.
    llm_keep_alive: str | None = Field(default=None, alias="AUTOBOT_LLM_KEEP_ALIVE")
    # Chat-graph planner node (#21023): off by default, no behaviour change.
    chat_planner_enabled: bool = Field(default=False, alias="AUTOBOT_CHAT_PLANNER_ENABLED")
    # Turns shorter than this skip the planner LLM call (up to the planner timeout per turn) (#21023).
    chat_planner_min_message_chars: int = Field(default=24, ge=0, alias="AUTOBOT_CHAT_PLANNER_MIN_MESSAGE_CHARS")
    # Chat-graph stall escalation (#21022): "stop" halts the turn, "ask" asks the human.
    chat_stall_escalation: Literal["stop", "ask"] = Field(default="stop", alias="AUTOBOT_CHAT_STALL_ESCALATION")
    # Longest answer to a stall question that reaches the prompt (#21022); longer text is truncated.
    chat_stall_answer_max_chars: int = Field(default=2000, ge=1, alias="AUTOBOT_CHAT_STALL_ANSWER_MAX_CHARS")
    # Topic guidance on the chat system prompt (intent_classifier.detect_topic / select_context_prompt, #21678).
    # OFF by default: it changes the prompt of every turn whose message matches a topic keyword.
    chat_topic_guidance_enabled: bool = Field(default=False, alias="AUTOBOT_CHAT_TOPIC_GUIDANCE")
    # Ask-the-human defaults (#10553): seconds to wait, then the escalation policy.
    ask_human_timeout_seconds: int = Field(default=300, ge=1, alias="AUTOBOT_ASK_HUMAN_TIMEOUT_SECONDS")
    ask_human_escalation_policy: Literal["abandon", "default", "re_ask"] = Field(
        default="abandon", alias="AUTOBOT_ASK_HUMAN_ESCALATION_POLICY"
    )

    @field_validator("chat_stall_escalation", "ask_human_escalation_policy", mode="before")
    @classmethod
    def _enum_names_its_variable(cls, value, info):
        """Fail fast on a typo, but name the variable and its allowed values."""
        field = cls.model_fields[info.field_name]
        allowed = field.annotation.__args__
        if value not in allowed:
            raise ValueError(f"{field.alias} must be one of {', '.join(allowed)}; got {value!r}")
        return value

    @field_validator("llamaindex_embedding_provider", mode="before", check_fields=False)
    @classmethod
    def _embedding_provider_is_lowercase(cls, value):
        """Every reader compares it with a lowercase name, so ``Ollama`` means ``ollama`` everywhere (#19730)."""
        return str(value).strip().lower()

    @field_validator("provider", mode="before", check_fields=False)
    @classmethod
    def _provider_is_known(cls, value):
        """``AUTOBOT_LLM_PROVIDER`` names a registry provider; an unknown one falls back, once, with a warning.

        ``config.llm.provider`` is read by startup paths beyond chat (agent schemas, per-agent routing), so
        failing fast would stop an install that never needed the chat route's registry. The chat route's
        ``configured_provider()`` would raise on it before its try/except, so the typo is replaced by the default.
        """
        name = str(value).strip().lower()
        if name in {p.value for p in LLMProvider}:
            return name
        allowed = ", ".join(sorted(p.value for p in LLMProvider))
        log_once(
            logger,
            logging.WARNING,
            "unknown_provider",
            "AUTOBOT_LLM_PROVIDER=%r is not a known provider (allowed: %s); using %r",
            value,
            allowed,
            DEFAULT_LLM_PROVIDER,
        )
        return DEFAULT_LLM_PROVIDER
