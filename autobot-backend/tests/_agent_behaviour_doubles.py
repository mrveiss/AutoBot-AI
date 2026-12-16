# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Doubles and the patching shared by the ``api.agent`` behaviour tests (#22754).

One set of collaborators for ``agent_behaviour_test.py`` and ``agent_stack_behaviour_test.py``, patched in at the
names ``api/agent.py`` uses, so no test reaches the AI Stack, the orchestrator, Redis, the event bus, a knowledge
base or a subprocess. Authentication is an overridden dependency; the orchestrator, the security layer and Redis
are the ``app.state`` the router reads.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from api import agent as agent_api
from api import agent_local_registry
from tests._behaviour_app import behaviour_client, build_app

#: Where the agent router is mounted in these tests.
BASE = "/api/agent"
USER = {"username": "alice", "role": "admin"}
#: The channel ``owner_channel`` derives for ``USER``.
CHANNEL = "agent:alice"
AGENTS = {
    "agents": [
        {"name": "rag", "type": "retrieval"},
        {"name": "chat", "type": "chat"},
        {"name": "research", "type": "research"},
    ]
}


def _ai_client() -> SimpleNamespace:
    return SimpleNamespace(
        list_available_agents=AsyncMock(return_value=AGENTS),
        multi_agent_query=AsyncMock(return_value={"outcome": "done"}),
        analyze_development_speedup=AsyncMock(return_value={"issues_found": 1}),
        health_check=AsyncMock(return_value={"status": "healthy"}),
    )


def _orchestrator() -> SimpleNamespace:
    result = {"tool_name": "respond_conversationally", "response_text": "hello back"}
    return SimpleNamespace(
        execute_goal=AsyncMock(return_value=result), pause_agent=AsyncMock(), resume_agent=AsyncMock()
    )


def _patch_publishers(monkeypatch, events: list) -> None:
    async def publish(channel, name, data) -> None:
        events.append((channel, name, data))

    async def publish_goal(goal, use_phi2, channel) -> None:
        events.append((channel, "user_message", {"message": goal}))
        events.append((channel, "goal_received", {"goal": goal, "use_phi2": use_phi2}))

    async def keep_all(results, _kb, _reader):
        return results

    monkeypatch.setattr(agent_api, "publish_event_safe", publish)
    monkeypatch.setattr(agent_api, "publish_goal_events", publish_goal)
    monkeypatch.setattr(agent_api, "filter_for_user_id", keep_all)
    monkeypatch.setattr(agent_api, "scoped_reader", lambda _user: "reader")


def install_agent_doubles(monkeypatch) -> SimpleNamespace:
    """Replace every collaborator ``api/agent.py`` reaches; return the doubles."""
    security = Mock()
    security.check_permission.return_value = True
    ns = SimpleNamespace(
        ai=_ai_client(),
        orchestrator=_orchestrator(),
        security=security,
        redis=Mock(),
        metrics=Mock(),
        events=[],
        registry=[],
        kb=None,
        monkeypatch=monkeypatch,
    )
    _patch_publishers(monkeypatch, ns.events)
    monkeypatch.setattr(agent_api, "get_ai_stack_client", AsyncMock(return_value=ns.ai))
    monkeypatch.setattr(agent_api, "prometheus_metrics", ns.metrics)
    monkeypatch.setattr(agent_api, "_enhance_context_with_kb", AsyncMock(return_value=None))
    monkeypatch.setattr(agent_local_registry, "local_registry_agents", lambda: ns.registry)
    return ns


def agent_client(ns: SimpleNamespace):
    """A client for the agent router; ``client.app.state`` holds the orchestrator, security layer and Redis."""
    overrides = {
        agent_api.get_current_user: lambda: USER,
        agent_api.check_admin_permission: lambda: True,
        agent_api.provide_config_manager: lambda: None,
        agent_api.provide_knowledge_base: lambda: ns.kb,
    }
    application = build_app(agent_api.router, BASE, overrides)
    application.state.orchestrator = ns.orchestrator
    application.state.security_layer = ns.security
    application.state.main_redis_client = ns.redis
    return behaviour_client(application)


def spawn(ns: SimpleNamespace, stdout: bytes = b"", stderr: bytes = b"", code: int = 0) -> SimpleNamespace:
    """Make ``asyncio.create_subprocess_exec`` hand back a finished fake process; return it."""
    process = SimpleNamespace(
        communicate=AsyncMock(return_value=(stdout, stderr)), returncode=code, kill=Mock(), wait=AsyncMock()
    )
    ns.monkeypatch.setattr(agent_api.asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    return process
