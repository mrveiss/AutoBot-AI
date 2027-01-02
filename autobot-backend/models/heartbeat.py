# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Heartbeat System Models (#1407)

SQLAlchemy models for scheduled agent wakeups and session persistence.
Tables: heartbeat_runs, heartbeat_run_events, agent_runtime_state,
        agent_wakeup_requests.
"""

import uuid
from enum import Enum
from typing import Any

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import relationship
from sqlalchemy.types import Uuid

from user_management.models.base import Base


class HeartbeatRunStatus(str, Enum):
    """Lifecycle states for a single heartbeat run (#1407)."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


class WakeupTrigger(str, Enum):
    """What caused this heartbeat run (#1407)."""

    INTERVAL = "interval"
    EVENT = "event"
    MANUAL = "manual"


class HeartbeatStatus(str, Enum):
    """Lifecycle status for an agent's heartbeat (GH#6476).

    ACTIVE     — heartbeat fires normally; user may re-disable freely.
    DISABLED   — user disabled; re-enable freely via PUT config.
    PAUSED     — stopped by a person or automatically (e.g. by a budget); an
                 automatic pause ends only with an administrator's approval
                 (see ``holds_automatic_pause``, #8734).
    ERROR      — agent entered an error state (e.g. repeated run failures);
                 heartbeat suspended until recovered via POST /recover.
    TERMINATED — permanently stopped; cannot be resumed.
    """

    ACTIVE = "active"
    DISABLED = "disabled"
    PAUSED = "paused"
    ERROR = "error"
    TERMINATED = "terminated"


#: An agent in one of these is stopped: no run of it starts until the stop ends (#24484).
STOPPED_STATUSES = frozenset(
    {HeartbeatStatus.PAUSED.value, HeartbeatStatus.ERROR.value, HeartbeatStatus.TERMINATED.value}
)


def status_before_stop(state: Any) -> str | None:
    """What a stop of *state* keeps in ``pre_pause_status``: active or disabled. An agent that is already stopped
    keeps the value of its first stop (#24484)."""
    return state.pre_pause_status if state.status in STOPPED_STATUSES else state.status


def new_control_id() -> uuid.UUID:
    """A fresh ``control_id``: every writer of a new status stamps one, so a failed control can tell its own change
    from any newer one, even one that wrote the same status and actor (#21376). A writer that puts an earlier
    state back keeps that state's id: it is the same pause, and the approval asked for it stays valid (#8734)."""
    return uuid.uuid4()


#: The name a pause by a budget policy stores, alone or as ``budget_policy:<policy id>``.
BUDGET_PAUSER = "budget_policy"
#: Names that are no person when they stand alone; an empty value names nobody.
_AUTOMATIC_PAUSERS = frozenset({"", "system", BUDGET_PAUSER})
#: The one prefix that names a person (``user:<id>``); every other ``<name>:<detail>`` is automatic.
_PERSON_PREFIX = "user"


def is_automatic_pauser(paused_by: str | None) -> bool:
    """Whether a stored ``paused_by`` names no person (#8734). The one definition of an automatic pause.

    A person is stored as a bare user id or login name. ``system:*``, ``budget_policy:*``, ``service:*``, any
    other ``<name>:<detail>`` and an empty value are automatic.
    """
    name, colon, _detail = (paused_by or "").strip().partition(":")
    return name != _PERSON_PREFIX if colon else name in _AUTOMATIC_PAUSERS


def holds_automatic_pause(state: Any) -> bool:
    """Whether *state* is under an automatic pause; an agent in error keeps the pause it had before (#8734)."""
    if state.status == HeartbeatStatus.PAUSED.value:
        return is_automatic_pauser(state.paused_by)
    return (
        state.status == HeartbeatStatus.ERROR.value and bool(state.paused_by) and is_automatic_pauser(state.paused_by)
    )


def automatic_pause_id(state: Any) -> uuid.UUID | None:
    """The ``control_id`` of the automatic pause *state* is under, or None (#8734)."""
    return state.control_id if holds_automatic_pause(state) else None


DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 300
DEFAULT_MAX_RUN_DURATION_SECONDS = 600


class AgentRuntimeState(Base):
    """Persistent runtime state per agent, survives restarts (#1407)."""

    __tablename__ = "agent_runtime_state"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id = Column(String(255), nullable=False, unique=True, index=True)
    heartbeat_interval_seconds = Column(Integer, nullable=False, default=DEFAULT_HEARTBEAT_INTERVAL_SECONDS)
    max_run_duration_seconds = Column(Integer, nullable=False, default=DEFAULT_MAX_RUN_DURATION_SECONDS)
    current_task_id = Column(String(255), nullable=True, index=True)
    session_params = Column(JSONB, nullable=True)
    last_heartbeat_at = Column(DateTime(timezone=True), nullable=True)
    extra = Column(JSONB, nullable=True)
    # Explicit status replaces the old heartbeat_enabled boolean (GH#6476).
    # A new row starts OFF: the heartbeat is opt-in, enabled only by a deliberate write (#21992, #15907).
    status = Column(String(32), nullable=False, default=HeartbeatStatus.DISABLED.value, index=True)
    paused_reason = Column(Text, nullable=True)
    paused_at = Column(DateTime(timezone=True), nullable=True)
    paused_by = Column(String(255), nullable=True)
    # Active or disabled, as it was before the stop: the end of the stop restores it. NULL means active (#24484)
    pre_pause_status = Column(String(32), nullable=True)
    # A fresh id per committed pause/resume/terminate: a failed control restores only its own change (#21376)
    control_id = Column(Uuid(as_uuid=True), nullable=True)
    # Error state metadata (MVA-1411)
    error_detail = Column(Text, nullable=True)
    error_at = Column(DateTime(timezone=True), nullable=True)
    error_code = Column(String(64), nullable=True)
    # Per-task worktree workspace (GH#6471)
    workspace_dir = Column(String(1024), nullable=True)
    preview_url = Column(String(512), nullable=True)
    preview_port = Column(Integer, nullable=True)

    @hybrid_property
    def heartbeat_enabled(self) -> bool:
        """Backward-compat property: True iff status is ACTIVE (GH#6476)."""
        return self.status == HeartbeatStatus.ACTIVE.value

    @heartbeat_enabled.setter
    def heartbeat_enabled(self, value: bool) -> None:
        if holds_automatic_pause(self):
            raise ValueError("an automatic pause asks for approval before it ends")
        self.status = HeartbeatStatus.ACTIVE.value if value else HeartbeatStatus.DISABLED.value
        self.control_id = new_control_id()
        self.pre_pause_status = None
        if value:
            # Clear pause metadata whenever the agent is re-enabled (P1: GH#6476)
            self.paused_reason = None
            self.paused_at = None
            self.paused_by = None

    @heartbeat_enabled.expression  # type: ignore[no-redef]
    @classmethod
    def heartbeat_enabled(cls):  # type: ignore[override]
        return cls.status == HeartbeatStatus.ACTIVE.value

    runs = relationship(
        "HeartbeatRun",
        back_populates="runtime_state",
        cascade="all, delete-orphan",
        order_by="HeartbeatRun.created_at.desc()",
    )
    wakeup_requests = relationship(
        "AgentWakeupRequest",
        back_populates="runtime_state",
        cascade="all, delete-orphan",
        order_by="AgentWakeupRequest.priority.desc()",
    )

    def __repr__(self) -> str:
        return f"<AgentRuntimeState agent={self.agent_id} status={self.status}>"


class HeartbeatRun(Base):
    """A single heartbeat execution for an agent (#1407)."""

    __tablename__ = "heartbeat_runs"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id = Column(String(255), nullable=False, index=True)
    runtime_state_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("agent_runtime_state.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status = Column(
        String(30),
        nullable=False,
        default=HeartbeatRunStatus.QUEUED.value,
        index=True,
    )
    trigger = Column(String(30), nullable=False, default=WakeupTrigger.INTERVAL.value)
    wakeup_context = Column(JSONB, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    tokens_used = Column(Integer, nullable=True)
    cost_usd = Column(Float, nullable=True)
    model = Column(String(255), nullable=True)
    provider = Column(String(100), nullable=True)
    error_message = Column(Text, nullable=True)

    runtime_state = relationship("AgentRuntimeState", back_populates="runs")
    events = relationship(
        "HeartbeatRunEvent",
        back_populates="run",
        cascade="all, delete-orphan",
        order_by="HeartbeatRunEvent.occurred_at",
    )

    def __repr__(self) -> str:
        return f"<HeartbeatRun id={self.id} agent={self.agent_id} status={self.status}>"


class HeartbeatRunEvent(Base):
    """Granular event within a heartbeat run (#1407)."""

    __tablename__ = "heartbeat_run_events"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("heartbeat_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_type = Column(String(100), nullable=False, index=True)
    message = Column(Text, nullable=True)
    payload = Column(JSONB, nullable=True)
    occurred_at = Column(String(50), nullable=False)

    run = relationship("HeartbeatRun", back_populates="events")

    def __repr__(self) -> str:
        return f"<HeartbeatRunEvent run={self.run_id} type={self.event_type}>"


class AgentWakeupRequest(Base):
    """Queued wakeup request consumed on the next heartbeat tick (#1407)."""

    __tablename__ = "agent_wakeup_requests"

    id = Column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    agent_id = Column(String(255), nullable=False, index=True)
    runtime_state_id = Column(
        Uuid(as_uuid=True),
        ForeignKey("agent_runtime_state.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    priority = Column(Integer, nullable=False, default=0, index=True)
    context = Column(JSONB, nullable=True)
    reason = Column(String(255), nullable=True)
    consumed_at = Column(DateTime(timezone=True), nullable=True)
    consumed_by_run_id = Column(Uuid(as_uuid=True), nullable=True)
    merged_count = Column(Integer, nullable=False, default=0)

    runtime_state = relationship("AgentRuntimeState", back_populates="wakeup_requests")

    def __repr__(self) -> str:
        return (
            f"<AgentWakeupRequest agent={self.agent_id} "
            f"priority={self.priority} consumed={self.consumed_at is not None}>"
        )
