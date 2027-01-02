# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
LLM Interface Models - Dataclasses and settings for LLM operations.

Extracted from llm_interface.py as part of Issue #381 god class refactoring.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from pydantic import Field, field_validator
from pydantic_settings import SettingsConfigDict

from autobot_shared.paths import project_root
from autobot_shared.ssot_config import config
from autobot_shared.ssot_llm_sampling import (
    TEMPERATURE_ENV,
    TOP_P_ENV,
    LegacySamplingSettings,
    coerce_sampling,
)
from constants.model_constants import ModelConfig, ModelConstants
from constants.network_constants import NetworkConstants

from .admission import AdmissionPriority
from .types import LLMType, ProviderType


class LLMSettings(LegacySamplingSettings):
    """LLM configuration using pydantic-settings for async config management"""

    # The project-root .env first (the file the SSOT reads), the cwd .env over it: a backend started from
    # autobot-backend/ resolves the sampling settings from the same file as ``config.llm_*`` (#23428).
    model_config = SettingsConfigDict(
        env_file=(str(project_root() / ".env"), ".env"),
        env_file_encoding="utf-8",
        extra="allow",
        populate_by_name=True,
    )

    # Ollama settings
    ollama_port: int = Field(
        default=NetworkConstants.OLLAMA_PORT,
        validation_alias="OLLAMA_PORT",
    )

    # Model settings - Uses centralized model constants
    default_model: str = Field(
        default=ModelConstants.DEFAULT_OLLAMA_MODEL,
        validation_alias="DEFAULT_LLM_MODEL",
    )
    # Sampling: AUTOBOT_LLM_TEMPERATURE / AUTOBOT_LLM_TOP_P are the settings (the SSOT ``config.llm_*``, the
    # default here); LLM_TEMPERATURE / LLM_TOP_P are deprecated aliases and the AUTOBOT_* name wins (#23428).
    temperature: float = Field(
        default_factory=lambda: config.llm_temperature,
        validation_alias="AUTOBOT_LLM_TEMPERATURE",
    )
    top_k: int = Field(
        default=ModelConfig.DEFAULT_TOP_K,
        validation_alias="LLM_TOP_K",
    )
    top_p: float = Field(
        default_factory=lambda: config.llm_top_p,
        validation_alias="AUTOBOT_LLM_TOP_P",
    )
    repeat_penalty: float = Field(
        default=ModelConfig.DEFAULT_REPEAT_PENALTY,
        validation_alias="LLM_REPEAT_PENALTY",
    )
    num_ctx: int = Field(
        default=ModelConfig.DEFAULT_NUM_CTX,
        validation_alias="LLM_CONTEXT_SIZE",
    )

    @field_validator("temperature", "top_p", mode="before")
    @classmethod
    def _lenient_sampling(cls, value: Any, info: Any) -> float:
        """An unparseable env value falls back to the SSOT value with a warning, as ``config.llm_*`` does."""
        canonical = TEMPERATURE_ENV if info.field_name == "temperature" else TOP_P_ENV
        fallback = config.llm_temperature if info.field_name == "temperature" else config.llm_top_p
        return coerce_sampling(value, fallback, canonical)

    # Performance settings - optimized for high-end hardware
    max_retries: int = Field(
        default=ModelConfig.MAX_RETRIES,
        validation_alias="LLM_MAX_RETRIES",
    )
    connection_pool_size: int = Field(
        default=ModelConfig.DEFAULT_CONNECTION_POOL_SIZE,
        validation_alias="LLM_POOL_SIZE",
    )
    max_concurrent_requests: int = Field(
        default=ModelConfig.DEFAULT_MAX_CONCURRENT_REQUESTS,
        validation_alias="LLM_MAX_CONCURRENT",
    )
    connection_timeout: float = Field(
        default=ModelConfig.DEFAULT_TIMEOUT,
        validation_alias="LLM_CONNECTION_TIMEOUT",
    )
    cache_ttl: int = Field(
        default=ModelConfig.DEFAULT_CACHE_TTL,
        validation_alias="LLM_CACHE_TTL",
    )

    # Streaming settings - using completion signal detection
    max_chunks: int = Field(
        default=ModelConfig.DEFAULT_MAX_CHUNKS,
        validation_alias="LLM_MAX_CHUNKS",
    )
    # Bound on every chunk incl. thinking-only ones, so a runaway think loop still ends (#23416)
    max_total_chunks: int = Field(
        default=ModelConfig.DEFAULT_MAX_TOTAL_CHUNKS,
        validation_alias="LLM_MAX_TOTAL_CHUNKS",
    )


@dataclass
class ToolDefinition:
    """Describes a tool that can be called by an LLM."""

    name: str
    description: str
    input_schema: dict  # JSON Schema object


@dataclass
class ToolCall:
    """A tool invocation returned by an LLM."""

    id: str
    name: str
    arguments: dict


#: ``finish_reason`` of an answer that stopped before the model ended it; such an answer is not cached (#24603).
INCOMPLETE_FINISH_REASON = "incomplete"

#: ``finish_reason`` when nothing recorded why the answer ended (a cache entry stored without one).
UNKNOWN_FINISH_REASON = "unknown"


@dataclass
class LLMResponse:
    """Structured LLM response"""

    content: str
    model: str = ""
    provider: str = ""
    tokens_used: int | None = None
    processing_time: float = 0.0
    cached: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)
    usage: Dict[str, int] = field(default_factory=dict)
    finish_reason: str = "stop"
    request_id: str = ""
    error: str | None = None
    fallback_used: bool = False
    provider_metadata: Dict[str, Any] | None = None
    hidden_params: Dict[str, Any] = field(default_factory=dict)
    tool_calls: List["ToolCall"] | None = None
    lightweight_mode_used: bool = False  # MVA-1993: Set when trivial tier is used
    reasoning_content: Optional[str] = None  # #10582: captured reasoning/thinking text
    time_to_first_token_seconds: float | None = None  # #14211: streaming TTFT, for Prometheus


@dataclass
class LLMChatMessage:
    """Chat message structure"""

    role: str  # "user", "assistant", "system"
    content: str
    metadata: Dict[str, Any] = field(default_factory=dict)


#: ``LLMRequest.metadata`` key: turn thinking off if the model the provider resolves supports it (#23532).
THINK_OFF_IF_CAPABLE = "think_off_if_capable"

#: What an OpenAI-compatible API gets when the request supplied no ``top_p`` (the old ``LLMRequest`` default).
UNSET_TOP_P = 1.0

#: What a vLLM engine gets when the request supplied no ``top_p`` (vLLM's own sampling default).
VLLM_UNSET_TOP_P = 0.95

#: vLLM accepts ``top_p`` only in (0, 1]; the OpenAI-compatible schema also accepts 0, which becomes this floor.
VLLM_MIN_TOP_P = 1e-5


def vllm_top_p(value: float) -> float:
    """*value* as a ``top_p`` vLLM accepts: anything at or below 0 is raised to :data:`VLLM_MIN_TOP_P`."""
    return max(value, VLLM_MIN_TOP_P)


@dataclass
class LLMRequest:
    """Standardized LLM request structure."""

    messages: List[Dict[str, str]]
    llm_type: LLMType | str = LLMType.GENERAL
    provider: ProviderType | None = None
    model_name: str | None = None
    temperature: float = field(default_factory=lambda: config.llm_temperature)  # the one home (#23428)
    max_tokens: int | None = None
    max_tokens_explicit: bool = False  # the caller set max_tokens; a task default is not a cap to send (#23416)
    top_p: float | None = None  # None = not supplied: Ollama uses settings.top_p, OpenAI-compatible APIs 1.0 (#23428)
    frequency_penalty: float = 0.0
    presence_penalty: float = 0.0
    stop: List[str] | None = None
    stream: bool = False
    structured_output: bool = False
    timeout: int = None
    retry_count: int = ModelConfig.MAX_RETRIES
    fallback_enabled: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)
    request_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    tools: List["ToolDefinition"] | None = None
    tool_choice: str | None = None  # "auto" | "none" | specific tool name
    lightweight_mode: bool = False  # Skip tools/RAG/memory for trivial queries
    # #17305: the JSON Schema `structured_output` asks the provider to enforce.
    # None keeps the bare-JSON behaviour (`json_object` where a provider has
    # it); a schema here is propagated by every provider that accepts one.
    json_schema: Dict[str, Any] | None = None
    # #21917: admission class. Callers that set nothing stay INTERACTIVE, which is
    # exactly today's behaviour; background jobs set AdmissionPriority.BACKGROUND.
    priority: AdmissionPriority = AdmissionPriority.INTERACTIVE
    # #23416: a streamed call's out-channel. A provider fills it from the stream's final chunk with the token counts it
    # reported (prompt_tokens / completion_tokens / total_tokens), its ``done_reason`` (#24603) and the ``model`` that
    # answered; the caller reads it once the stream ends. ``LLMService.stream`` passes it through ``**kwargs``; the
    # str-yield contract is unchanged.
    usage_sink: Dict[str, Any] | None = field(default=None, repr=False, compare=False)


__all__ = [
    "THINK_OFF_IF_CAPABLE",
    "LLMSettings",
    "ToolDefinition",
    "ToolCall",
    "LLMResponse",
    "LLMChatMessage",
    "LLMRequest",
]
