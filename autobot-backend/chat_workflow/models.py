# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Data models for chat workflow management.

Issue #656: Implements Agent Zero's LogItem pattern with StreamingMessage class
for stable message identity and distinct stream/update operations.
"""

import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from chat_workflow.delta_stream import (
    CONTENT_MODE_DELTA,
    CONTENT_MODE_FINAL,
    CONTENT_MODE_REPLACE,
    DeltaStream,
    IncrementalCleaner,
    active_delta_stream,
)
from chat_workflow.thought_markers import unwrap_invented_tags

if TYPE_CHECKING:
    from async_chat_workflow import WorkflowMessage
    from security.authority import Authority

logger = logging.getLogger(__name__)


# Issue #716 / #11867: Canonical patterns for internal continuation prompts that
# the LLM sometimes echoes back verbatim. These are never legitimate user-facing
# content and must be stripped from the final message. This is the single source
# of truth — chat_workflow.manager imports from here (no duplicate list).
_INTERNAL_PROMPT_PATTERNS = [
    re.compile(
        r"\*\*CRITICAL MULTI-STEP TASK INSTRUCTIONS.*?\*\*YOUR RESPONSE:\*\*",
        re.DOTALL | re.IGNORECASE,
    ),
    re.compile(r"User is in the middle of a multi-step task\. \d+ step\(s\) have been completed\."),
    re.compile(r"\*\*ORIGINAL USER REQUEST \(analyze this.*?\)\:\*\*"),
    re.compile(
        r"\*\*DECISION PROCESS:\*\*.*?\*\*IF TASK IS COMPLETE\*\*.*?TOOL_CALL",
        re.DOTALL | re.IGNORECASE,
    ),
    re.compile(r"\*\*IF MORE STEPS NEEDED\*\*.*?`<TOOL_CALL", re.DOTALL),
    re.compile(r"---\s*\n\*\*CRITICAL MULTI-STEP.*?---", re.DOTALL | re.IGNORECASE),
]


def filter_internal_prompts(text: str) -> str:
    """Strip internal continuation prompts the LLM echoes back (Issue #716).

    Canonical implementation (Issue #11867 consolidation): the union of the two
    previously-duplicated filters. Behaviour is deliberately conservative — if no
    internal-prompt pattern matched, the input is returned byte-for-byte unchanged
    so legitimate assistant output (including its own whitespace) is never touched.
    Newline collapsing + strip run ONLY when an echo was actually removed.

    Args:
        text: LLM response text that may contain echoed internal prompts

    Returns:
        Text with internal prompts removed, or the original text if none present
    """
    filtered = text
    for pattern in _INTERNAL_PROMPT_PATTERNS:
        filtered = pattern.sub("", filtered)

    if filtered == text:
        # No internal-prompt echo present — return untouched.
        return text

    # An echo was stripped; clean up the blank runs it left behind.
    filtered = re.sub(r"\n{3,}", "\n\n", filtered)
    logger.debug(
        "[Issue #716] Filtered internal prompts from response (original: %d chars, filtered: %d chars)",
        len(text),
        len(filtered),
    )
    return filtered.strip()


class StreamingOperation(Enum):
    """Type of streaming operation performed."""

    CREATE = "create"  # New message created
    STREAM = "stream"  # Content appended (for LLM tokens)
    UPDATE = "update"  # Content replaced (for progress updates)


@dataclass
class StreamingMessage:
    """
    Message with stable identity for streaming updates.

    Issue #656: Implements Agent Zero's LogItem pattern with distinct
    stream() (append) and update() (replace) operations for cleaner
    streaming message accumulation and deduplication.

    Attributes:
        id: Stable UUID for message identity across updates
        type: Message type (response, thought, planning, progress, etc.)
        content: Current accumulated content
        metadata: Structured key-value pairs
        version: Increments on each update (for frontend deduplication)
        operation: Last operation performed (create, stream, update)

    Usage:
        # For LLM streaming tokens (accumulate)
        msg = StreamingMessage(type="response")
        for chunk in llm_stream:
            msg.stream(chunk)
            yield msg.to_workflow_message()

        # For progress updates (replace)
        progress = StreamingMessage(type="progress")
        progress.update("Step 1/5...")
        yield progress.to_workflow_message()
        progress.update("Step 2/5...")  # Replaces previous
        yield progress.to_workflow_message()
    """

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    type: str = "response"
    content: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    version: int = 0
    operation: StreamingOperation = StreamingOperation.CREATE
    _chunks: List[str] = field(default_factory=list, init=False, repr=False)
    # #23257: delta stream state (unused unless the request opted in): raw chunks not yet framed, the cleaner, seq
    _delta_pending: List[str] = field(default_factory=list, init=False, repr=False)
    _cleaner: Optional[IncrementalCleaner] = field(default=None, init=False, repr=False)
    _seq: int = field(default=0, init=False, repr=False)
    _replace_only: bool = field(default=False, init=False, repr=False)  # an update was framed: no more deltas

    def __getattribute__(self, name: str) -> Any:
        """Issue #1313: Auto-flush chunk buffer when content is read."""
        if name == "content":
            chunks = object.__getattribute__(self, "_chunks")
            if chunks:
                cur = object.__getattribute__(self, "__dict__")["content"]
                joined = cur + "".join(chunks)
                object.__getattribute__(self, "__dict__")["content"] = joined
                chunks.clear()
        return object.__getattribute__(self, name)

    def stream(self, chunk: str) -> "StreamingMessage":
        """
        Append content (for streaming LLM tokens).
        Issue #1313: Accumulate in list, join on read boundaries for O(1) append.

        Args:
            chunk: Text chunk to append

        Returns:
            self for method chaining
        """
        self._chunks.append(chunk)
        if active_delta_stream() is not None:
            self._delta_pending.append(chunk)  # #23257
        self.version += 1
        self.operation = StreamingOperation.STREAM
        return self

    def update(self, content: str) -> "StreamingMessage":
        """
        Replace content (for progress updates).

        Use this for progress messages where each update should replace
        the previous content entirely.

        Args:
            content: New content to replace existing

        Returns:
            self for method chaining
        """
        self._chunks.clear()
        self.content = content
        self.version += 1
        self.operation = StreamingOperation.UPDATE
        return self

    def set_type(self, message_type: str) -> "StreamingMessage":
        """
        Change the message type.

        Use when transitioning between types (e.g., response → thought).

        Args:
            message_type: New message type

        Returns:
            self for method chaining
        """
        self.type = message_type
        self.version += 1
        return self

    def set_metadata(self, key: str, value: Any) -> "StreamingMessage":
        """
        Set a metadata key-value pair.

        Args:
            key: Metadata key
            value: Metadata value

        Returns:
            self for method chaining
        """
        self.metadata[key] = value
        self.version += 1
        return self

    def merge_metadata(self, updates: Dict[str, Any]) -> "StreamingMessage":
        """
        Merge multiple metadata key-value pairs.

        Args:
            updates: Dictionary of metadata to merge

        Returns:
            self for method chaining
        """
        self.metadata.update(updates)
        self.version += 1
        return self

    def to_workflow_message(self, filter_prompts: bool = False) -> "WorkflowMessage":
        """
        Convert to WorkflowMessage for yielding.

        Issue #716: Applies filter to remove internal continuation prompts
        that LLM sometimes echoes back. These should never be shown to users.
        Issue #1313: filter_prompts is now opt-in (only on final message) to avoid
        running 6 expensive regex patterns on every streaming chunk. During
        streaming, raw content is sent; frontend already strips tags visually.

        Args:
            filter_prompts: If True, apply internal prompt filtering. Only set
                True on final/complete messages — not per-chunk.

        Returns:
            WorkflowMessage with streaming metadata for frontend handling
        """
        stream = active_delta_stream()
        if stream is not None and not filter_prompts and not self._replace_only:
            if self.operation == StreamingOperation.STREAM:
                return self._delta_frame(stream)  # #23257: the opted-in client gets the new text only
        content = unwrap_invented_tags(self.content)  # #22249: the same cleaner the stored reply gets
        if filter_prompts:
            content = self._filter_internal_prompts(content)
        if stream is None:
            return self._frame(content)
        self._replace_only = True  # #23257: an update or filtered text is not a delta of what was sent; replace
        self._seq += 1
        return self._frame(content, {"content_mode": CONTENT_MODE_REPLACE, "seq": self._seq})

    def _frame(self, content: str, extra: Optional[Dict[str, Any]] = None) -> "WorkflowMessage":
        """The WorkflowMessage for *content* with the streaming metadata (*extra* only in delta mode)."""
        from async_chat_workflow import WorkflowMessage

        return WorkflowMessage(
            type=self.type,
            content=content,
            id=self.id,  # Use same ID for stable identity
            metadata={
                **self.metadata,
                "message_id": self.id,  # Backwards compat
                "version": self.version,
                "operation": self.operation.value,
                "streaming": True,
                **(extra or {}),
            },
        )

    def _delta_frame(self, stream: DeltaStream) -> "WorkflowMessage":
        """#23257: the text this chunk settled, with the message's next ``seq``; the final frame carries the rest."""
        self._seq += 1
        if stream.is_closed(self.id):  # already sent its final: replace, never append to text the final holds
            self._replace_only = True
            extra = {"content_mode": CONTENT_MODE_REPLACE, "seq": self._seq, "after_final": True}
            return self._frame(unwrap_invented_tags(self.content), extra)
        self._cleaner = self._cleaner or IncrementalCleaner()
        delta = self._cleaner.feed("".join(self._delta_pending))
        self._delta_pending.clear()
        stream.track(self)
        return self._frame(delta, {"content_mode": CONTENT_MODE_DELTA, "seq": self._seq})

    def final_workflow_message(self) -> "WorkflowMessage":
        """#23257: the full cleaned content (the cumulative stream's last chunk), closing a delta stream."""
        self._seq += 1
        return self._frame(unwrap_invented_tags(self.content), {"content_mode": CONTENT_MODE_FINAL, "seq": self._seq})

    def _filter_internal_prompts(self, text: str) -> str:
        """Filter out internal continuation prompts that LLM echoes back (Issue #716).

        Delegates to the canonical module-level :func:`filter_internal_prompts`
        (Issue #11867 consolidation) so there is a single source of truth for the
        patterns and behaviour.

        Args:
            text: Content that may contain echoed internal prompts

        Returns:
            Text with internal prompts removed
        """
        return filter_internal_prompts(text)

    def to_dict(self) -> Dict[str, Any]:
        """
        Convert to dictionary for serialization.

        Returns:
            Dictionary representation
        """
        return {
            "id": self.id,
            "type": self.type,
            "content": self.content,
            "metadata": self.metadata,
            "version": self.version,
            "operation": self.operation.value,
        }


@dataclass
class AgentContext:
    """
    Context for hierarchical agent delegation.

    Issue #657: Implements Agent Zero's subordinate agent pattern where complex
    tasks can be delegated to child agents. This enables better task decomposition
    and parallel execution of independent subtasks.

    Attributes:
        agent_id: Unique identifier for this agent instance
        level: Depth in hierarchy (0 = root, 1+ = subordinates)
        parent_id: ID of parent agent (None for root)
        max_depth: Maximum allowed delegation depth (prevents infinite delegation)
        session_id: Associated chat session ID
        created_at: When this agent context was created

    Usage:
        # Root agent
        root_ctx = AgentContext(agent_id="root", level=0)

        # Subordinate agent
        sub_ctx = AgentContext(
            agent_id="sub-123",
            level=1,
            parent_id="root"
        )
    """

    agent_id: str
    level: int = 0
    parent_id: str | None = None
    max_depth: int = 3
    session_id: str | None = None
    created_at: float = field(default_factory=time.time)

    def can_delegate(self) -> bool:
        """Check if this agent can delegate to subordinates."""
        return self.level < self.max_depth

    def create_subordinate_context(self, subordinate_id: str) -> "AgentContext":
        """
        Create context for a subordinate agent.

        Args:
            subordinate_id: ID for the new subordinate

        Returns:
            New AgentContext for the subordinate

        Raises:
            ValueError: If max delegation depth would be exceeded
        """
        if not self.can_delegate():
            raise ValueError(f"Cannot delegate: already at max depth {self.max_depth}")

        return AgentContext(
            agent_id=subordinate_id,
            level=self.level + 1,
            parent_id=self.agent_id,
            max_depth=self.max_depth,
            session_id=self.session_id,
        )

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "agent_id": self.agent_id,
            "level": self.level,
            "parent_id": self.parent_id,
            "max_depth": self.max_depth,
            "session_id": self.session_id,
            "created_at": self.created_at,
            "can_delegate": self.can_delegate(),
        }


@dataclass
class LLMIterationContext:
    """
    Context for LLM continuation iterations.

    Issue #375: Groups related parameters passed through multiple methods
    in the LLM continuation loop to reduce long parameter lists.
    Issue #2310: Added consecutive_invalid_tool_calls counter for auto-inject
    available-tools reminder after repeated invalid tool calls.
    """

    ollama_endpoint: str
    selected_model: str
    session_id: str
    terminal_session_id: str
    used_knowledge: bool
    rag_citations: List[Dict[str, Any]]
    workflow_messages: List["WorkflowMessage"]
    execution_history: List[Dict[str, Any]] = field(default_factory=list)
    system_prompt: str | None = None
    initial_prompt: str | None = None
    message: str | None = None
    agent_context: AgentContext | None = None  # Issue #657: Agent hierarchy
    consecutive_invalid_tool_calls: int = 0  # Issue #2310: Track invalid tool calls
    parse_failures: int = 0  # #21843: unparsed-TOOL_CALL re-asks this turn, bounded by limits.INVALID_CALL_LIMIT
    context: Dict[str, Any] = field(default_factory=dict)  # Issue #4264: Request-level context for hooks
    # GH#11160: work item this run executes + its declared approval-gated action
    # categories, resolved upstream (where a DB session exists) so the tool seam
    # can gate on them without a DB round-trip.
    work_item_id: str | None = None
    requires_approval_before: List[str] = field(default_factory=list)
    # #13821: the authenticated caller's RBAC role, resolved by a trusted
    # server-side producer. Its own field rather than a `context` lookup at the
    # seam, so the value that reaches MCPDispatcher cannot be a client-supplied
    # key that slipped through. Defaults to the same "user" every downstream
    # seam already defaulted to.
    auth_role: str = "user"
    # #18430: HMAC fingerprints of the exact calls a person was SHOWN and said yes to in the chat interrupt
    # (set only by the graph's execute_tools path, from a decision that request_approval bound). Its own
    # field, not a `context` key, for the reason auth_role is: `context` is copied from the request.
    # A call whose fingerprint is absent is still held; nothing in here ever lifts line 3.
    approved_fingerprints: frozenset = frozenset()
    # #21843: the subset of those yeses given on a card that displayed the verifier's flag. Only a yes in here
    # lifts a verifier flag; server-side only, for the reason `approved_fingerprints` is.
    flag_seen_fingerprints: frozenset = frozenset()
    # #21843: the verifier's plan-time reading per call fingerprint ({"flagged", "reason", "label"}), carried in the
    # graph state. The dispatch seam reuses it, so one call gets one reading; only a call never planned is read there.
    verifier_verdicts: dict = field(default_factory=dict)
    # #22283: the one call whose fingerprint was just consumed, as (fingerprint, params object): the same call's
    # second enforcement on its way to run (an MCP-registry tool is enforced at the seam and again at dispatch)
    # runs once without asking again. Server-side only; a fresh context per resume starts with none.
    consumed_grant: Optional[tuple] = None
    # #19957: the categories this run declared, taken before an approved dispatch clears them from `context`, so a
    # delegate spawned in that dispatch inherits them (None: not captured; read `context` instead).
    declared_snapshot: Optional[tuple] = None
    # #19957: the gates this run enforced when its approved dispatch began, before `requires_approval_before` was
    # cleared for that dispatch. The authority a delegate inherits (both engines) is built from this, not the clear.
    approval_gates_snapshot: Optional[frozenset] = None
    # #16950: authority inherited from the principals this run acts for -- a delegating
    # parent's gates, boundary and grants. Met with the run's own at every seam that
    # enforces one, so no hop can widen it. None: nothing inherited.
    authority: "Authority | None" = None

    @property
    def attachment_floor(self) -> bool:
        """True when this turn carries attached files, or its chat ever did (#20195); server-set keys only."""
        from autobot_shared.ai_lines import ATTACHMENT_CHAT_KEY, ATTACHMENT_TURN_KEY

        context = self.context or {}
        return context.get(ATTACHMENT_TURN_KEY) is True or context.get(ATTACHMENT_CHAT_KEY) is True

    @property
    def attachment_floor_waived(self) -> bool:
        """True when an admin's ``chat.auto_approve_attachment_turns`` lifts the attachment floor for this turn."""
        from autobot_shared.ai_lines import ATTACHMENT_AUTO_APPROVE_KEY

        return self.attachment_floor and (self.context or {}).get(ATTACHMENT_AUTO_APPROVE_KEY) is True

    @property
    def approve_every_call(self) -> bool:
        """True when every tool call needs a person's approval because of attached files (#20195).

        The turn carries files, or its chat ever did (the model's earlier output derived from them sits in
        history), unless the admin setting waives that. Read from ``context`` where the workflow stamps it each
        turn from server state; a client that sends a key can only tighten its own turn, never loosen one.
        """
        return self.attachment_floor and not self.attachment_floor_waived


def _governable_agent_id(source: Dict[str, Any]) -> str | None:
    """The ``agent_id`` a context may govern its run with (#16950).

    A context bag can carry a client's or a peer's claim. Naming a bounded profile
    only restricts the run, so it is honoured as a self-restriction. Naming an
    executor is a grant, and only the trusted overlay may make one:
    ``session_role.apply_role`` pins it alongside ``PINNED_ROLE_CONTEXT_KEY``. An
    unpinned executor claim is renamed to an id no profile holds, so it resolves to
    the default boundary with a warning, exactly as an unknown id does (GH#13588).
    """
    from chat_workflow.session_role import PINNED_ROLE_CONTEXT_KEY
    from orchestration.agent_registry import is_unbounded_agent_id

    agent_id = source.get("agent_id")
    if agent_id and is_unbounded_agent_id(agent_id) and source.get(PINNED_ROLE_CONTEXT_KEY) != agent_id:
        logger.warning(
            "Unpinned executor agent_id %r in a request context: default boundary applies (#16950)", agent_id
        )
        return f"unpinned:{agent_id}"
    return agent_id


def build_governed_identity(
    source: Dict[str, Any], session_id: str
) -> "tuple[AgentContext | None, str | None, List[str]]":
    """Extract governed execution identity from a request/state context bag.

    Returns ``(agent_context, work_item_id, requires_approval_before)`` (GH#11159/#11160).
    ``agent_context`` is built from a governed ``agent_id`` (a registered agent
    profile id) when present, so the production tool-dispatch seam can enforce that
    agent's ``forbidden_work`` manifest. The work-item fields carry the declared
    approval gates resolved upstream. All absent → a plain, ungoverned run.

    Trust boundary: enforcement is fail-safe under a user-controlled context — a
    caller can only *add* restrictions to their own run, never lift them. An omitted
    ``agent_id`` forbids nothing (there is no identity to bound); an *unrecognised*
    one resolves to the default boundary rather than to none (GH#13588), so a typo
    cannot buy free rein. But for these to be a real control a *trusted* server-side
    path must populate them; a future trusted producer must override, not merge
    with, user-supplied keys.
    """
    agent_id = _governable_agent_id(source)
    agent_context = AgentContext(agent_id=agent_id, session_id=session_id) if agent_id else None
    work_item_id = source.get("work_item_id")
    raw_categories = source.get("requires_approval_before") or []
    categories = list(raw_categories) if isinstance(raw_categories, (list, tuple)) else []
    return agent_context, work_item_id, categories


@dataclass
class WorkflowSession:
    """Represents an active chat workflow session"""

    session_id: str
    workflow: Any  # AsyncChatWorkflow instance
    created_at: float = field(default_factory=time.time)
    last_activity: float = field(default_factory=time.time)
    message_count: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)
    conversation_history: List[Dict[str, str]] = field(default_factory=list)  # Track conversation context

    def kb_principal(self):
        """The principal chat grounding reads the KB as (#16664).

        Built from the stamped ``metadata["user_id"]`` / ``["org_id"]``. A turn with no user id
        reads as ``SYSTEM_SCOPE`` -- non-private facts only -- never as an unscoped read.
        """
        from knowledge.search_filters import principal_for_identity

        return principal_for_identity(self.metadata.get("user_id"), self.metadata.get("org_id"))
