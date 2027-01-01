# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Common Type Definitions for AutoBot

Provides reusable type definitions to replace generic Dict[str, Any] patterns.
"""

from enum import Enum
from typing import Any, Dict, FrozenSet, List, NewType

# Type alias for timestamp strings (ISO 8601 format)
TimestampStr = str

# JSON-compatible types
# Note: Using Any to avoid Pydantic recursive type alias issues

JSONPrimitive = str | int | float | bool | None
JSONValue = Any  # Simplified to avoid recursion - represents any JSON-serializable value
JSONArray = List[Any]
JSONObject = Dict[str, Any]

# Metadata type - used for generic key-value metadata storage
# More specific than Dict[str, Any] as values must be JSON-serializable
Metadata = Dict[str, Any]

# Metrics dictionary - numeric values with string keys
MetricsDict = Dict[str, int | float]

# Configuration types
ConfigValue = str | int | float | bool | List[str] | Dict[str, str]
ConfigDict = Dict[str, ConfigValue]

# Search/Filter types
FilterValue = str | int | float | bool | List[str]
FilterDict = Dict[str, FilterValue]

# Entity ID types (for documentation/clarity)
EntityId = str
SessionId = str
ChatId = str
UserId = str
WorkflowId = str

# Status types
StatusDict = Dict[str, str | bool | int | float | TimestampStr]

# Error context type
ErrorContext = Dict[str, str | int | float | bool | List[str]]

# Document/Content types
DocumentContent = Dict[str, str | int | float | List[str] | Metadata]
SearchResultDict = Dict[str, str | float | int | Metadata]
SearchResultDicts = List[SearchResultDict]

# Optional wrapper types for common patterns
OptionalStr = str | None
OptionalInt = int | None
OptionalFloat = float | None
OptionalBool = bool | None
OptionalMetadata = Metadata | None

# Message type constants for chat/streaming systems
# Used for deduplication logic and persistence filtering

# Issue #13452: two distinct types, not two aliases of frozenset[str]. The two
# collections below answer different questions and were once aliased to each
# other, which silently deleted terminal output, terminal commands and approval
# requests from restored chat history (#13402). NewType makes assigning one
# where the other is expected a type error rather than a comment nobody reads.
#
#   SkipPersistenceTypes: "is this message persisted somewhere other than the
#       websocket broadcast path?"
#   StreamingTypes:       "may an earlier frame of this type be discarded in
#       favour of a longer one?" — api/chat.py::_process_streaming_groups keeps
#       only the longest message per 2-minute window for every type listed.
SkipPersistenceTypes = NewType("SkipPersistenceTypes", FrozenSet[str])
StreamingTypes = NewType("StreamingTypes", FrozenSet[str])


class MessageTypes(str, Enum):
    """Message types in the chat system.

    Issue #650: Extended to include display-related types for frontend filtering.

    Issue #13452: promoted from a bare constant bag to an enum. ``(str, Enum)``
    rather than ``StrEnum`` — the shape ``autobot_shared.browser.base.Capability``
    and ``autobot_shared.status_enums`` already use, and the one that keeps this
    module importable on Python 3.10 (``StrEnum`` is 3.11+) as well as the 3.14
    that CI runs. Members compare and hash equal to their string values, so
    existing ``message_type in <set>`` checks against plain strings are unaffected.
    """

    # Streaming LLM response types - these accumulate tokens progressively
    LLM_RESPONSE = "llm_response"
    LLM_RESPONSE_CHUNK = "llm_response_chunk"
    RESPONSE = "response"

    # Terminal/command types
    TERMINAL_COMMAND = "terminal_command"
    TERMINAL_OUTPUT = "terminal_output"
    COMMAND_APPROVAL_REQUEST = "command_approval_request"

    # System message types
    SYSTEM = "system"
    ERROR = "error"
    UNTYPED = "default"

    # User message types
    USER = "user"
    TERMINAL_INTERPRETATION = "terminal_interpretation"

    # Issue #650: Display-related types for frontend filtering
    # These types allow users to toggle visibility of different message categories
    THOUGHT = "thought"  # LLM internal reasoning ([THOUGHT]...[/THOUGHT])
    PLANNING = "planning"  # LLM task planning ([PLANNING]...[/PLANNING])
    DEBUG = "debug"  # Debug/diagnostic messages
    UTILITY = "utility"  # Utility/tool status messages
    SOURCES = "sources"  # Knowledge base source references
    PROGRESS = "progress"  # Progress indicators for long-running tasks
    TOOL = "tool"  # Tool execution status
    HINT = "hint"  # Helpful hints/suggestions
    WARNING = "warning"  # Warning messages (non-fatal)
    INFO = "info"  # Informational messages
    KNOWLEDGE_LOOKUP = "knowledge_lookup"  # Matching passages shown because no model answered (#24536)

    # Issue #3232: chain-of-thought reasoning-trace events emitted by
    # chat_workflow/cot_events.py. Live-stream-only signals, never persisted.
    AGENT_STEP_START = "agent.step.start"
    AGENT_STEP_COMPLETE = "agent.step.complete"
    AGENT_TOOL_CALL = "agent.tool.call"
    AGENT_TOOL_RESULT = "agent.tool.result"
    AGENT_LLM_CHUNK = "agent.llm.chunk"
    AGENT_PLAN = "agent.plan"


# Frozenset of message types that should NOT be persisted in websockets.py
# These are either:
# 1. Streaming types that accumulate tokens progressively (persisted once at completion)
# 2. Types explicitly persisted by their source (tool_handler, chat_integration, etc.)
#
# Issue #350 Root Cause Fix: Adding explicitly-persisted types prevents duplication
# from multiple persistence paths (websocket broadcast + explicit persistence).
SKIP_WEBSOCKET_PERSISTENCE_TYPES: SkipPersistenceTypes = SkipPersistenceTypes(
    frozenset(
        [
            # Streaming LLM response types - persisted once at completion
            MessageTypes.LLM_RESPONSE.value,
            MessageTypes.LLM_RESPONSE_CHUNK.value,
            MessageTypes.RESPONSE.value,
            # Terminal types - explicitly persisted by chat_integration.py and service.py
            MessageTypes.TERMINAL_COMMAND.value,
            MessageTypes.TERMINAL_OUTPUT.value,
            # Approval request - explicitly persisted by tool_handler.py::_persist_approval_request()
            MessageTypes.COMMAND_APPROVAL_REQUEST.value,
            # Terminal interpretation - explicitly persisted by llm_handler.py
            MessageTypes.TERMINAL_INTERPRETATION.value,
            # Issue #3232: Chain-of-thought reasoning trace events — ephemeral, not
            # persisted to chat history since they are live-stream-only signals.
            MessageTypes.AGENT_STEP_START.value,
            MessageTypes.AGENT_STEP_COMPLETE.value,
            MessageTypes.AGENT_TOOL_CALL.value,
            MessageTypes.AGENT_TOOL_RESULT.value,
            MessageTypes.AGENT_LLM_CHUNK.value,
            MessageTypes.AGENT_PLAN.value,
        ]
    )
)

# Message types whose text accumulates progressively across a single turn, so a
# later frame supersedes an earlier one with the same timestamp + sender.
#
# Issue #13162: this MUST stay a strict subset of SKIP_WEBSOCKET_PERSISTENCE_TYPES
# and must NOT be aliased to it. The two sets answer different questions:
#   - SKIP_WEBSOCKET_PERSISTENCE_TYPES: "is this persisted somewhere else?"
#     (true for terminal/approval types, which their own handlers persist)
#   - STREAMING_MESSAGE_TYPES: "may an earlier frame of this type be discarded
#     in favour of a longer one?" (true ONLY for token-accumulating LLM output)
# api/chat.py::_process_streaming_groups keeps just the longest message per
# 2-minute window for every type listed here, so aliasing the two made
# merge_messages silently drop terminal output, terminal commands, approval
# requests and reasoning-trace events from restored chat history.
STREAMING_MESSAGE_TYPES: StreamingTypes = StreamingTypes(
    frozenset(
        [
            MessageTypes.LLM_RESPONSE.value,
            MessageTypes.LLM_RESPONSE_CHUNK.value,
            MessageTypes.RESPONSE.value,
        ]
    )
)


# Event types that are genuinely system-wide: infrastructure telemetry with no
# tenant in the payload under any spelling. `/api/ws` delivers these to every
# connected client when no owner can be resolved; everything else is WITHHELD
# (#17428, owner ruling 2026-09-25).
#
# AN ALLOWLIST, NOT A DENYLIST, and that is the whole design. A denylist of
# known-sensitive types cannot see a new one, so a newly added scoped event
# would be public by default. Here the default is private and a broadcast is a
# declaration a reviewer sees. Same shape as `MIRRORED_TO_GLOBAL_SUBSCRIBERS`
# in `live_event_manager.py`, landing on #17375 for the fan-out side.
#
# Each entry names its publisher, so a stale one is findable. Adding a type
# here makes it visible to every authenticated client -- that is the review.
BROADCAST_EVENT_TYPES: frozenset = frozenset(
    {
        "npu_worker_status_change",  # services/load_balancer.py:648 -- worker health
        "npu.worker.removed",  # services/npu_worker_manager.py:1086 -- worker lifecycle
        "worker_capability_report",  # worker_node.py:292 -- capability advertisement
        "worker_task_start",  # worker_node.py:389 -- worker telemetry, no tenant fields
        "worker_task_end",  # worker_node.py:405 -- worker telemetry, no tenant fields
        "log_message",  # diagnostics.py:157,192,252 -- the operator log stream
        # api/agent.py:754,797 -- AgentOrchestrator is a process-wide singleton,
        # so its run state is genuinely everyone's, and both payloads are a fixed
        # sentence with no identifier. Found only after a first pass concluded
        # they did not exist: they publish through a private two-argument
        # `_publish_event_safe(event_name, data)` that hardcodes the channel, so
        # neither `publish_event(` nor a channel argument appears on their lines.
        "agent_paused",
        "agent_resumed",
    }
)
