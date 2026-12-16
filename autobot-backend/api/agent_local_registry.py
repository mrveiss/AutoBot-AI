# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Local orchestration registry agents for /agents/available (#6828; split out of api/agent.py)."""

from typing import Dict, List

from type_defs.ai_stack_agents import agent_names


def local_registry_agents() -> List[dict]:
    """Agents from the canonical in-process AgentCapabilityRegistry (#6828).

    Exposes the orchestration profiles (capabilities + specializations) through
    the same response shape as AI Stack agents so /agents/available is the one
    unified "find an agent that can do X" entry point.
    """
    from orchestration.agent_registry import get_default_capability_registry

    agents = []
    for profile in get_default_capability_registry().get_all().values():
        capabilities = sorted({c.value for c in profile.capabilities} | set(profile.specializations))
        agents.append(
            {
                "name": profile.agent_id,
                "description": f"Local orchestration agent ({profile.agent_type})",
                "capabilities": capabilities,
                "status": profile.availability_status,
            }
        )
    return agents


def _capability_dicts(agents_info: dict, capabilities: Dict[str, dict]) -> List[dict]:
    """AI Stack agents as capability-info dicts (#281: known capabilities, else a generic entry)."""
    roster = []
    for agent in agent_names(agents_info):
        info = capabilities.get(
            agent, {"description": f"AI agent: {agent}", "capabilities": ["general_processing"]}
        ).copy()  # copy so the constant is never modified
        info["name"] = agent
        info["status"] = "available"
        roster.append(info)
    return roster


def merged_agent_roster(agents_info: dict, capabilities: Dict[str, dict]) -> List[dict]:
    """The one agent roster: AI Stack agents plus the local registry (#23100).

    Both /agents/available and /agents/status take their agents and their count from here.
    """
    roster = _capability_dicts(agents_info, capabilities)
    known = {a["name"] for a in roster}
    roster.extend(a for a in local_registry_agents() if a["name"] not in known)
    return roster
