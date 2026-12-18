# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""TestClient behaviour tests for the ``api.agent`` AI Stack routes (#22754).

Replaces the ``inspect.getsource`` assertions of ``TestBatch70AgentMigrations``, ``TestBatch71AgentMigrations`` and
``TestBatch72AgentMigrations`` (``execute_orchestrated_goal``, ``coordinate_multi_agent_task``,
``comprehensive_research_task``, ``analyze_development_task``, ``list_available_agents``, ``get_agents_status``,
``agent_health``). A failing AI Stack call is a fixed 500 envelope (``AGENT`` prefix, category ``server_error``) that
never carries its cause, an ``AIStackError`` maps to its 400 or 503, a refusal keeps its status, and a success
answers with the shape its response model promises. The AI Stack, the knowledge base and the local registry are the
doubles of ``tests/_agent_behaviour_doubles.py``.

The two routes whose success body is not asserted here (``/research/comprehensive``, ``/development/analyze``) are
judged by what they send to the AI Stack and by their failure modes.
"""

from __future__ import annotations

from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api import agent as agent_api
from api import agent_local_registry
from services.ai_stack_client import AIStackError
from tests._agent_behaviour_doubles import BASE, agent_client, install_agent_doubles
from tests._behaviour_app import LEAK, assert_error_envelope

_error = partial(assert_error_envelope, prefix="AGENT")  # error_code_prefix="AGENT" on every handler covered
_GOAL = {"goal": "find the document"}
_TASK = {"task": "t", "agents": ["rag", "chat"]}
_QUERY = {"research_query": "q"}


@pytest.fixture
def ns(monkeypatch):
    return install_agent_doubles(monkeypatch)


@pytest.fixture
def client(ns):
    return agent_client(ns)


def _ai_error(ns, error: Exception) -> None:
    ns.ai.multi_agent_query.side_effect = error


def _dev_error(ns, error: Exception) -> None:
    ns.ai.analyze_development_speedup.side_effect = error


def _status_error(ns, error: Exception) -> None:
    ns.ai.health_check.side_effect = error


def _registry_error(ns, error: Exception) -> None:
    def broken():
        raise error

    ns.monkeypatch.setattr(agent_local_registry, "local_registry_agents", broken)


# (operation, call, breaker): the route and how to make its AI Stack call fail
_ROUTES = [
    ("execute_orchestrated_goal", lambda c: c.post(f"{BASE}/goal/orchestrated", json=_GOAL), _ai_error),
    ("coordinate_multi_agent_task", lambda c: c.post(f"{BASE}/multi-agent/coordinate", json=_TASK), _ai_error),
    ("comprehensive_research_task", lambda c: c.post(f"{BASE}/research/comprehensive", json=_QUERY), _ai_error),
    ("analyze_development_task", lambda c: c.post(f"{BASE}/development/analyze", json={}), _dev_error),
    ("get_agents_status", lambda c: c.get(f"{BASE}/agents/status"), _status_error),
]
_CONTEXTS = {
    "execute_orchestrated_goal": "Orchestrated goal execution",
    "coordinate_multi_agent_task": "Multi-agent coordination",
    "comprehensive_research_task": "Comprehensive research",
    "analyze_development_task": "Development analysis",
    "get_agents_status": "Agent status check",
}
_IDS = [r[0] for r in _ROUTES]


@pytest.mark.parametrize(("operation", "call", "breaker"), _ROUTES, ids=_IDS)
def test_a_failing_ai_stack_call_is_a_fixed_500_envelope_that_never_leaks(client, ns, operation, call, breaker):
    breaker(ns, RuntimeError(LEAK))

    response = call(client)

    assert _error(response, 500, "server_error", operation) == {"operation": operation}


@pytest.mark.parametrize(("operation", "call", "breaker"), _ROUTES, ids=_IDS)
@pytest.mark.parametrize(("upstream", "answered"), [(None, 503), (404, 400), (500, 503)], ids=["none", "4xx", "5xx"])
def test_an_ai_stack_error_is_a_400_or_a_503_that_names_the_operation(
    client, ns, operation, call, breaker, upstream, answered
) -> None:
    breaker(ns, AIStackError("upstream said no", status_code=upstream))

    response = call(client)

    assert response.status_code == answered
    assert response.json()["detail"]["context"] == _CONTEXTS[operation]


# ------------------------------------------------------------- execute_orchestrated_goal


def _orchestrate(client, **body):
    return client.post(f"{BASE}/goal/orchestrated", json={**_GOAL, **body})


def test_an_orchestrated_goal_picks_the_best_agent_and_answers_its_result(client, ns) -> None:
    response = _orchestrate(client, goal="search the document knowledge", priority="high")

    data = response.json()["data"]
    assert response.status_code == 200
    assert (data["agents_used"], data["coordination_mode"], data["priority"]) == (["rag"], "single", "high")
    # The typed result model also emits its optional fields (as null); the AI Stack's outcome survives as an extra.
    assert (data["goal"], data["result"]["outcome"]) == ("search the document knowledge", "done")
    assert (data["context_used"], data["knowledge_base_integrated"]) == (False, True)
    ns.ai.multi_agent_query.assert_awaited_once_with(
        query="search the document knowledge", agents=["rag"], coordination_mode="single"
    )


def test_an_orchestrated_goal_reports_the_knowledge_base_context_it_used(client, ns) -> None:
    ns.monkeypatch.setattr(agent_api, "_enhance_context_with_kb", AsyncMock(return_value="facts"))

    assert _orchestrate(client).json()["data"]["context_used"] is True


@pytest.mark.parametrize(
    ("body", "mode"),
    [
        ({"agents": ["rag", "chat"], "goal": "analyze docs"}, "sequential"),
        ({"agents": ["rag", "chat"], "goal": "hello"}, "parallel"),
        ({"agents": ["rag", "chat"], "goal": "hello", "coordination_mode": "sequential"}, "sequential"),
        ({"agents": ["rag"], "goal": "hello"}, "single"),
    ],
    ids=["keyword", "default", "explicit", "one-agent"],
)
def test_an_orchestrated_goal_chooses_its_coordination_mode(client, ns, body, mode) -> None:
    response = _orchestrate(client, **body)

    assert (response.status_code, response.json()["data"]["coordination_mode"]) == (200, mode)
    assert ns.ai.multi_agent_query.call_args.kwargs["coordination_mode"] == mode


def test_an_orchestrated_goal_naming_only_unavailable_agents_is_a_400(client, ns) -> None:
    response = _orchestrate(client, agents=["ghost"])

    assert response.status_code == 400
    assert response.json()["detail"].startswith("None of the specified agents are available.")
    ns.ai.multi_agent_query.assert_not_called()


def test_an_agent_list_that_cannot_be_read_falls_back_to_the_default_agents(client, ns) -> None:
    ns.ai.list_available_agents.side_effect = RuntimeError(LEAK)

    response = _orchestrate(client, goal="hello")

    assert (response.status_code, response.json()["data"]["agents_used"]) == (200, ["chat"])
    assert LEAK not in response.text


@pytest.mark.parametrize("body", [{"goal": ""}, {"max_execution_time": 5}], ids=["empty", "too-short"])
def test_an_orchestrated_goal_with_a_bad_body_is_a_422(client, ns, body) -> None:
    assert _orchestrate(client, **body).status_code == 422
    ns.ai.multi_agent_query.assert_not_called()


# ----------------------------------------------------------- coordinate_multi_agent_task


def test_a_coordinated_task_answers_its_counts_and_forwards_the_strategy(client, ns) -> None:
    body = {**_TASK, "subtasks": [{"step": "a"}], "dependencies": [{"a": "b"}, {"b": "c"}]}

    response = client.post(f"{BASE}/multi-agent/coordinate", json=body)

    data = response.json()["data"]
    assert response.status_code == 200
    assert (data["task"], data["agents_used"], data["coordination_strategy"]) == ("t", ["rag", "chat"], "adaptive")
    assert (data["subtasks_count"], data["dependencies_count"], data["result"]["outcome"]) == (1, 2, "done")
    ns.ai.multi_agent_query.assert_awaited_once_with(query="t", agents=["rag", "chat"], coordination_mode="adaptive")


def test_a_coordinated_task_without_subtasks_counts_zero(client) -> None:
    data = client.post(f"{BASE}/multi-agent/coordinate", json=_TASK).json()["data"]

    assert (data["subtasks_count"], data["dependencies_count"]) == (0, 0)


def test_a_coordinated_task_naming_an_unavailable_agent_is_a_400_that_names_it(client, ns) -> None:
    response = client.post(f"{BASE}/multi-agent/coordinate", json={"task": "t", "agents": ["rag", "ghost"]})

    assert response.status_code == 400
    assert response.json()["detail"].startswith("Agents not available: ['ghost'].")
    ns.ai.multi_agent_query.assert_not_called()


@pytest.mark.parametrize("body", [{"task": "t", "agents": []}, {"task": "", "agents": ["rag"]}], ids=["agents", "task"])
def test_a_coordinated_task_with_nothing_to_coordinate_is_a_422(client, body) -> None:
    assert client.post(f"{BASE}/multi-agent/coordinate", json=body).status_code == 422


# ----------------------------------------------------------- comprehensive_research_task


def _research(client, **body):
    return client.post(f"{BASE}/research/comprehensive", json={"research_query": "q", **body})


@pytest.mark.parametrize(
    ("body", "agents"),
    [
        ({}, ["research", "web_research_assistant"]),
        ({"include_web": False}, ["research"]),
        ({"include_code_search": True}, ["research", "web_research_assistant", "npu_code_search"]),
    ],
    ids=["default", "no-web", "code-search"],
)
def test_research_asks_the_agents_its_flags_select_in_sequence(client, ns, body, agents) -> None:
    _research(client, **body)

    call = ns.ai.multi_agent_query.call_args.kwargs
    assert (call["query"], call["agents"], call["coordination_mode"]) == ("q", agents, "sequential")


def test_research_prefixes_the_query_with_the_knowledge_base_facts_it_found(client, ns) -> None:
    ns.kb = SimpleNamespace(search=AsyncMock(return_value=[{"content": "a fact"}]))

    _research(client)

    assert "- a fact..." in ns.ai.multi_agent_query.call_args.kwargs["query"]
    assert ns.kb.search.call_args.kwargs["top_k"] == 3


def test_research_goes_ahead_with_the_plain_query_when_the_knowledge_base_fails(client, ns) -> None:
    ns.kb = SimpleNamespace(search=AsyncMock(side_effect=RuntimeError(LEAK)))

    response = _research(client)

    assert ns.ai.multi_agent_query.call_args.kwargs["query"] == "q"
    assert LEAK not in response.text


def test_research_with_an_empty_query_is_a_422(client, ns) -> None:
    assert _research(client, research_query="").status_code == 422
    ns.ai.multi_agent_query.assert_not_called()


# ------------------------------------------------------------ analyze_development_task


def test_development_analysis_forwards_the_path_and_type_to_the_ai_stack(client, ns) -> None:
    client.post(f"{BASE}/development/analyze", json={"analysis_type": "quick", "target_path": "src"})

    ns.ai.analyze_development_speedup.assert_awaited_once_with(code_path="src", analysis_type="quick")


# -------------------------------------------------------------- list_available_agents


def _local(name: str, *capabilities: str) -> dict:
    return {"name": name, "description": "local", "capabilities": list(capabilities), "status": "idle"}


def test_the_available_agents_merge_the_ai_stack_and_the_local_registry_once_each(client, ns) -> None:
    ns.registry = [_local("reviewer", "code_review"), _local("rag", "dup")]

    data = client.get(f"{BASE}/agents/available").json()["data"]

    assert data["total_agents"] == 4
    assert [a["name"] for a in data["agents"]] == ["rag", "chat", "research", "reviewer"]
    assert data["coordination_modes"] == ["parallel", "sequential", "intelligent"]
    assert data["multi_agent_support"] is True
    assert data["agents"][0] == {
        **agent_api.AGENT_CAPABILITIES["rag"],
        "name": "rag",
        "status": "available",
    }


def test_an_agent_the_ai_stack_lists_without_known_capabilities_gets_the_general_ones(client, ns) -> None:
    ns.ai.list_available_agents.return_value = {"agents": [{"name": "mystery", "type": "x"}]}

    agent = client.get(f"{BASE}/agents/available").json()["data"]["agents"][0]

    assert agent == {
        "name": "mystery",
        "description": "AI agent: mystery",
        "capabilities": ["general_processing"],
        "status": "available",
    }


def test_the_capability_filter_keeps_agents_whose_capability_contains_the_text_in_any_case(client, ns) -> None:
    ns.registry = [_local("reviewer", "code_review")]

    data = client.get(f"{BASE}/agents/available", params={"capability": "CODE"}).json()["data"]

    assert [a["name"] for a in data["agents"]] == ["reviewer"]
    assert data["total_agents"] == 1


def test_an_unreachable_ai_stack_serves_the_local_registry_alone(client, ns) -> None:
    ns.registry = [_local("reviewer", "code_review")]
    ns.monkeypatch.setattr(agent_api, "get_ai_stack_client", AsyncMock(side_effect=AIStackError("down")))

    response = client.get(f"{BASE}/agents/available")

    assert response.status_code == 200
    assert [a["name"] for a in response.json()["data"]["agents"]] == ["reviewer"]


def test_a_failing_local_registry_is_a_fixed_500_envelope_that_never_leaks(client, ns) -> None:
    _registry_error(ns, RuntimeError(LEAK))

    response = client.get(f"{BASE}/agents/available")

    assert _error(response, 500, "server_error", "list_available_agents") == {"operation": "list_available_agents"}


# ---------------------------------------------------------------- get_agents_status


def test_the_agents_status_reports_the_stack_health_and_what_its_agents_enable(client, ns) -> None:
    ns.ai.list_available_agents.return_value = {
        "agents": [{"name": "npu_code_search", "type": "code"}, {"name": "research", "type": "r"}]
    }

    data = client.get(f"{BASE}/agents/status").json()["data"]

    assert [a["name"] for a in data["available_agents"]] == ["npu_code_search", "research"]
    assert (data["ai_stack_status"], data["total_agents"], data["multi_agent_coordination"]) == ("healthy", 2, True)
    assert (data["npu_acceleration"], data["research_capabilities"], data["development_tools"]) == (True, True, False)


# ------------------------------------------------------------------- agent_health


def test_a_healthy_stack_answers_every_capability_true(client) -> None:
    response = client.get(f"{BASE}/health/detailed")

    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "healthy"
    assert (body["ai_stack_available"], body["multi_agent_coordination"], body["advanced_capabilities"]) == (True,) * 3
    assert body["timestamp"] and body["error"] is None


def test_a_stack_that_reports_degraded_answers_every_capability_false(client, ns) -> None:
    ns.ai.health_check.return_value = {"status": "degraded"}

    body = client.get(f"{BASE}/health/detailed").json()

    assert body["status"] == "degraded"
    flags = (body["ai_stack_available"], body["multi_agent_coordination"], body["advanced_capabilities"])
    assert flags == (False,) * 3


def test_a_stack_that_fails_is_a_200_degraded_answer_with_a_fixed_error_that_never_leaks(client, ns) -> None:
    ns.ai.health_check.side_effect = RuntimeError(LEAK)

    response = client.get(f"{BASE}/health/detailed")

    assert response.status_code == 200
    assert (response.json()["status"], response.json()["error"]) == ("degraded", "Internal server error")
    assert LEAK not in response.text
