# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which orchestrated agents a request may reach, given its originator's authority (#16957, #16950).

An admitted A2A peer's task runs through the orchestrator, which routes it to
internal agents. Several of those read a knowledge or memory store, and nothing
asked whether the peer may: ``QUERY_MEMORY`` was granted by trust level and checked
nowhere. The routing decision is the one choke point every A2A task passes before
any agent runs, and the only place the originator's authority is in scope. So the
check happens here, for every agent the decision would run.

Every agent type the orchestrator can route to is classified below, either as
needing a capability or as needing none, with the reason. **An unclassified agent
is refused to an external originator (fail closed).** ``DistributedAgentManager``
accepts agent types at runtime, so a test over the known set cannot be the only
line: a plugin-registered agent that nobody classified must not reach a peer
unchecked. ``capability_requirements_test`` still fails on an unclassified built-in
agent, so the refusal is not the first anyone hears of it.
"""

from __future__ import annotations

from typing import Dict, Iterable, List

from a2a.trust_score import TrustCapability
from security.authority import Authority

#: Agents whose work reads a knowledge or memory store, from reading each handler.
REQUIRED_CAPABILITY: Dict[str, TrustCapability] = {
    # The RAG route asks the KB librarian for documents first (agent_execution._execute_rag_agent).
    "rag": TrustCapability.QUERY_MEMORY,
    # The KB librarian searches the knowledge base.
    "knowledge_retrieval": TrustCapability.QUERY_MEMORY,
    # librarian_assistant holds a KnowledgeBase, and can also add documents to it.
    "research": TrustCapability.QUERY_MEMORY,
    # Reads and writes per-session working memory and the agent diary.
    "sentiment_analysis": TrustCapability.QUERY_MEMORY,
    # Distributed: searches the indexed codebase, a knowledge store.
    "npu_code_search": TrustCapability.QUERY_MEMORY,
}

#: Agents that read no knowledge or memory store, with the reason, so "needs nothing"
#: is a recorded decision rather than an omission.
NEEDS_NO_CAPABILITY: Dict[str, str] = {
    "chat": "answers from the model and the request's own history; reads no store",
    "orchestrator": "the fallback returns a fixed response",
    "data_analysis": "analyses the data in the request",
    "code_generation": "generates from the request",
    "translation": "translates the request",
    "summarization": "summarises the request",
    "image_analysis": "analyses the image in the request",
    "audio_processing": "processes the audio in the request",
    # Distributed: classifies the request; its Redis use is its own cache.
    "classification": "classifies the request; its Redis use is a classification cache",
}


#: Agents whose work is generating or running commands, with the reason: the privilege level
#: lives here beside the two tables above, not in a separate list (#20186). Reaching one needs
#: the originator to hold ``COMMAND_PERMISSION`` explicitly; a peer's authority leaves RBAC at
#: top, which would grant it by default, so top alone never suffices.
COMMAND_RUNNING: Dict[str, str] = {
    "system_commands": "generates and validates a shell command for the caller to run",
}

#: The RBAC permission an originator must hold to reach a command-running agent (``security_layer``).
COMMAND_PERMISSION = "allow_shell_execute"


def _holds_command_permission(authority: Authority) -> bool:
    """Whether *authority* explicitly lists ``COMMAND_PERMISSION`` (top, ``None``, does not count)."""
    return authority.permissions is not None and COMMAND_PERMISSION in authority.permissions


def _may_reach(authority: Authority, agent: str) -> bool:
    """Whether *authority* may reach *agent*: only a classified agent, and only with what it requires."""
    if agent in COMMAND_RUNNING:
        return _holds_command_permission(authority)
    if agent in NEEDS_NO_CAPABILITY:
        return True
    required = REQUIRED_CAPABILITY.get(agent)
    if required is None:
        return authority.capabilities is None  # unclassified: only an unconstrained (internal) authority
    return authority.has_capability(required.value)


def refused_agents(authority: Authority | None, agent_types: Iterable[str]) -> List[str]:
    """The agents in *agent_types* that *authority* may not reach.

    ``None`` is an originator nobody carried through: it holds nothing, so it fails closed
    like an anonymous peer. A system or autonomous originator must pass an ``Authority``
    that lists what it holds (``COMMAND_PERMISSION`` for a command-running agent).
    """
    holder = authority if authority is not None else Authority(capabilities=frozenset(), permissions=frozenset())
    return [agent for agent in agent_types if not _may_reach(holder, agent)]


def llm_route_refused(agent_types: Iterable[str]) -> List[str]:
    """The agents a model-chosen route may not name: command-running or unclassified.

    The router has no originator authority in scope, so it cannot positively allow
    anything on a caller's behalf. It refuses what no caller could be shown to be
    allowed; store-reading agents are still checked against the real authority by
    ``refused_agents`` once the decision reaches ``process_with_legacy_agents``.
    """
    classified = NEEDS_NO_CAPABILITY.keys() | REQUIRED_CAPABILITY.keys()
    return [a for a in agent_types if a in COMMAND_RUNNING or a not in classified]


def refusal(refused: List[str]) -> Dict[str, object]:
    """The orchestrator's answer when a request's originator may not reach the agents it routed to."""
    needed = sorted({REQUIRED_CAPABILITY[agent].value for agent in refused if agent in REQUIRED_CAPABILITY})
    privileged = sorted(agent for agent in refused if agent in COMMAND_RUNNING)
    known = REQUIRED_CAPABILITY.keys() | COMMAND_RUNNING.keys()
    unclassified = sorted(agent for agent in refused if agent not in known)
    reasons = [f"capabilities its originator does not hold: {', '.join(needed)}"] if needed else []
    if privileged:
        reasons.append(f"command-running agents need the {COMMAND_PERMISSION} permission: {', '.join(privileged)}")
    if unclassified:
        reasons.append(f"agents not classified for external originators: {', '.join(unclassified)}")
    return {
        "status": "refused",
        "response": "This request was refused -- " + "; ".join(reasons),
        "refused_agents": refused,
        "missing_capabilities": needed,
        "unclassified_agents": unclassified,
        "command_agents": privileged,
        "routing_strategy": "refused_by_capability",
    }
