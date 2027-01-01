# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The data types agents exchange, and the helpers that build and move them.

Extracted verbatim from ``base_agent.py`` (#15950). That module sat at its
grandfathered size ceiling, so nothing could be added to it until something came
out -- and this is what came out, because it is the one part of it with no
dependency on ``BaseAgent`` at all: a request, a response, a health report, and
the factory and serde over them.

``base_agent.py`` re-exports every name defined here, so the forty existing
``from agents.base_agent import ...`` sites keep working unchanged. New code
should import from this module directly.
"""

import json
import uuid
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List

from autobot_shared.status_enums import AgentStatus  # #7504 consolidation


class AgentDeploymentMode(Enum):
    """Agent deployment modes"""

    LOCAL = "local"
    CONTAINER = "container"
    REMOTE = "remote"


# Performance optimization: O(1) lookup for available agent statuses (Issue #326)
AVAILABLE_AGENT_STATUSES = {AgentStatus.HEALTHY, AgentStatus.DEGRADED, AgentStatus.UNKNOWN}

#: A ping answer slower than this, in milliseconds, reads as degraded.
DEGRADED_PING_MS = 5000


def status_from_ping(answered: bool | None, response_time_ms: float) -> AgentStatus:
    """The health one ping shows. ``None`` means the agent gave no answer to read (#24547)."""
    if answered is None:
        return AgentStatus.UNKNOWN
    if not answered:
        return AgentStatus.UNHEALTHY
    return AgentStatus.DEGRADED if response_time_ms > DEGRADED_PING_MS else AgentStatus.HEALTHY


#: How long one agent waits for another's reply, in seconds, unless the caller says otherwise.
AGENT_REQUEST_TIMEOUT_S = 30.0


@dataclass
class AgentRequest:
    """Standardized agent request format"""

    request_id: str
    agent_type: str
    action: str
    payload: Dict[str, Any]
    context: Dict[str, Any] | None = None
    priority: str = "normal"  # low, normal, high, urgent
    timeout: float = AGENT_REQUEST_TIMEOUT_S
    metadata: Dict[str, Any] | None = None
    # #16950: on whose behalf this request runs, and the hops it crossed -- from the
    # inbound message's header, so a peer's request is never taken for this agent's own.
    originator: str | None = None
    chain: List[str] = field(default_factory=list)
    # #16968: the verified user this request runs for, set only by an authenticated producer and
    # never read from ``context`` (caller-supplied). None means no session-keyed memory is touched.
    user_id: str | None = None


@dataclass
class StandardizedAgentResponse:
    """Standardized agent response format"""

    request_id: str
    agent_type: str
    status: str  # success, error, partial
    result: Any
    error: str | None = None
    execution_time: float = 0.0
    metadata: Dict[str, Any] | None = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization"""
        return {
            "request_id": self.request_id,
            "agent_type": self.agent_type,
            "status": self.status,
            "result": self.result,
            "error": self.error,
            "execution_time": self.execution_time,
            "metadata": self.metadata or {},
        }


@dataclass
class AgentHealth:
    """Agent health information"""

    agent_type: str
    status: AgentStatus
    deployment_mode: AgentDeploymentMode
    last_heartbeat: datetime
    response_time_ms: float
    success_rate: float
    error_count: int
    resource_usage: Dict[str, Any]
    capabilities: List[str]
    details: Dict[str, Any] | None = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization"""
        return {
            "agent_type": self.agent_type,
            "status": self.status.value,
            "deployment_mode": self.deployment_mode.value,
            "last_heartbeat": self.last_heartbeat.isoformat(),
            "response_time_ms": self.response_time_ms,
            "success_rate": self.success_rate,
            "error_count": self.error_count,
            "resource_usage": self.resource_usage,
            "capabilities": self.capabilities,
            "details": self.details or {},
        }


# Utility functions for agent management


def create_agent_request(
    agent_type: str,
    action: str,
    payload: Dict[str, Any],
    context: Dict[str, Any] | None = None,
    priority: str = "normal",
    timeout: float = AGENT_REQUEST_TIMEOUT_S,
) -> AgentRequest:
    """Helper function to create standardized agent requests"""
    return AgentRequest(
        request_id=str(uuid.uuid4()),
        agent_type=agent_type,
        action=action,
        payload=payload,
        context=context or {},
        priority=priority,
        timeout=timeout,
        metadata={
            "created_at": datetime.now(tz=timezone.utc).isoformat(),
            "source": "autobot_orchestrator",
        },
    )


#: Fields only a trusted local producer sets (#16968, #16950). They never cross the wire in either
#: direction: serialization omits them and deserialization drops them, so a payload cannot assert a user.
PRODUCER_ONLY_FIELDS = frozenset({"user_id", "originator", "chain"})


def serialize_agent_request(request: AgentRequest) -> str:
    """Serialize agent request for transmission (producer-only fields are omitted)."""
    return json.dumps({f.name: getattr(request, f.name) for f in fields(request) if f.name not in PRODUCER_ONLY_FIELDS})


def deserialize_agent_request(data: str) -> AgentRequest:
    """Deserialize agent request from transmission; producer-only fields in the payload are dropped."""
    parsed = json.loads(data)
    for name in PRODUCER_ONLY_FIELDS:
        parsed.pop(name, None)
    return AgentRequest(**parsed)


def serialize_agent_response(response: StandardizedAgentResponse) -> str:
    """Serialize agent response for transmission"""
    return json.dumps(response.to_dict())


def deserialize_agent_response(data: str) -> StandardizedAgentResponse:
    """Deserialize agent response from transmission"""
    parsed = json.loads(data)
    return StandardizedAgentResponse(**parsed)
