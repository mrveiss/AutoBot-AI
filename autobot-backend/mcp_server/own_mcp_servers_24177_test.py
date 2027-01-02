# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Our own MCP servers start with the installed SDK and answer its client (#24177).

Both registered their handlers in a way the SDK dropped in version 2. No test loaded them, so nobody saw it.
"""

import importlib.util
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from mcp import Client
from mcp.types import TextContent

from autobot_shared.network_constants import ServiceURLs
from autobot_shared.paths import project_root

_MCP = project_root() / "autobot-infrastructure" / "shared" / "mcp"
_KNOWLEDGE = _MCP / "tools" / "knowledge-base-mcp" / "autobot_knowledge_mcp" / "server.py"
_PROMETHEUS = _MCP / "servers" / "prometheus-mcp" / "server.py"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def knowledge():
    return _load(_KNOWLEDGE, "own_knowledge_mcp_24177").KnowledgeBaseMCPServer()


@pytest.fixture
def prometheus():
    return _load(_PROMETHEUS, "own_prometheus_mcp_24177")


@pytest.mark.parametrize("setting", [None, ""], ids=["unset", "empty"])
def test_the_prometheus_server_starts_without_its_address_setting(monkeypatch, setting):
    """Without AUTOBOT_PROMETHEUS_URL it asks the monitoring node; the name of that address was wrong once."""
    monkeypatch.delenv("AUTOBOT_PROMETHEUS_URL", raising=False)
    if setting is not None:
        monkeypatch.setenv("AUTOBOT_PROMETHEUS_URL", setting)
    assert _load(_PROMETHEUS, "own_prometheus_mcp_no_setting_24177").PROMETHEUS_URL == ServiceURLs.PROMETHEUS_API


#: ``legacy`` goes over streams with the handshake a client on standard input and output uses.
@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_the_knowledge_server_lists_and_runs_its_tools(knowledge, mode):
    knowledge._knowledge_stats = AsyncMock(return_value=[TextContent(type="text", text="12 documents")])
    async with Client(knowledge.server, mode=mode) as client:
        listed = {tool.name for tool in (await client.list_tools()).tools}
        answer = await client.call_tool("knowledge_stats", {"include_details": True})
    assert listed == {"search_knowledge", "add_knowledge", "knowledge_stats", "summarize_topic", "vector_search"}
    assert (answer.content[0].text, answer.is_error) == ("12 documents", False)
    knowledge._knowledge_stats.assert_awaited_once_with({"include_details": True})


@pytest.mark.parametrize(
    "error, said", [(httpx.ConnectError("refused"), "Failed to connect"), (ValueError("bad value"), "bad value")]
)
async def test_a_failed_knowledge_call_is_marked_as_failed(knowledge, error, said):
    knowledge._search_knowledge = AsyncMock(side_effect=error)
    async with Client(knowledge.server) as client:
        answer = await client.call_tool("search_knowledge", {"query": "relay"})
        unknown = await client.call_tool("no_such_tool", {})
    assert answer.is_error and said in answer.content[0].text
    assert unknown.is_error and "no_such_tool" in unknown.content[0].text


async def test_a_refusal_of_the_backend_is_marked_as_failed(knowledge):
    refusal = MagicMock(json=MagicMock(return_value={"success": False, "error": "store down"}))
    knowledge._get_client = AsyncMock(return_value=MagicMock(post=AsyncMock(return_value=refusal)))
    async with Client(knowledge.server) as client:
        for tool, arguments in (
            ("search_knowledge", {"query": "relay"}),
            ("add_knowledge", {"content": "The relay restarts at three."}),
            ("knowledge_stats", {}),
            ("summarize_topic", {"topic": "relay"}),
            ("vector_search", {"query": "relay"}),
        ):
            answer = await client.call_tool(tool, arguments)
            assert answer.is_error and "store down" in answer.content[0].text, tool


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_the_prometheus_server_lists_and_runs_its_tools(prometheus, monkeypatch, mode):
    query = AsyncMock(return_value=[TextContent(type="text", text="cpu 12 %")])
    monkeypatch.setattr(prometheus, "query_metric", query)
    async with Client(prometheus.app, mode=mode) as client:
        listed = [tool.name for tool in (await client.list_tools()).tools]
        answer = await client.call_tool("query_metric", {"query": "cpu"})
        failed = await client.call_tool("query_metric", {})
    assert sorted(listed) == sorted({*_PROMETHEUS_READS, "list_available_metrics"})
    assert (answer.content[0].text, answer.is_error) == ("cpu 12 %", False)
    assert failed.is_error and "query_metric" in failed.content[0].text
    query.assert_awaited_once_with("cpu")


_PROMETHEUS_READS = {
    "query_metric": {"query": "up"},
    "query_range": {"query": "up"},
    "get_system_metrics": {},
    "get_service_health": {},
    "get_vm_metrics": {"vm_ip": "192.0.2.7"},
}


@pytest.mark.parametrize("tool, arguments", _PROMETHEUS_READS.items(), ids=_PROMETHEUS_READS)
async def test_no_answer_from_prometheus_is_a_failure_and_no_data_is_not(prometheus, monkeypatch, tool, arguments):
    """The shared client answers None when Prometheus cannot be asked, and an empty result when it has nothing."""
    for name, empty in (("query_instant", {"result": []}), ("query_range_series", [])):
        monkeypatch.setattr(prometheus, name, AsyncMock(side_effect=[None, *[empty] * 9]))
    async with Client(prometheus.app) as client:
        unanswered = await client.call_tool(tool, arguments)
        no_data = await client.call_tool(tool, arguments)
    assert unanswered.is_error and "did not answer" in unanswered.content[0].text
    assert not no_data.is_error


@pytest.mark.parametrize("status, body", [(503, {}), (200, {"status": "error"})])
async def test_a_refused_list_of_metrics_is_a_failure(prometheus, monkeypatch, status, body):
    response = MagicMock(status=status, json=AsyncMock(return_value=body))
    pooled = MagicMock()
    pooled.tracked_request.return_value.__aenter__ = AsyncMock(return_value=response)
    pooled.tracked_request.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(prometheus, "get_http_client", lambda: pooled)
    async with Client(prometheus.app) as client:
        answer = await client.call_tool("list_available_metrics", {})
    assert answer.is_error and "did not return the list" in answer.content[0].text
    (method, url), kwargs = pooled.tracked_request.call_args
    assert method == "GET" and url.endswith("/api/v1/label/__name__/values")
    assert kwargs["timeout"].total == 10


@pytest.mark.parametrize("known, missing", [(0, "CPU: N/A"), (1, "Load (1m): N/A"), (2, "Load (1m): N/A")])
async def test_a_machine_with_only_one_figure_is_still_listed(prometheus, monkeypatch, known, missing):
    """The three queries are load, CPU and memory, in this order; only one of them knows the machine."""
    answers = [{"result": []}, {"result": []}, {"result": []}]
    answers[known] = {"result": [{"metric": {"instance": "node:9100"}, "value": [0, "0.5"]}]}
    monkeypatch.setattr(prometheus, "query_instant", AsyncMock(side_effect=answers))
    async with Client(prometheus.app) as client:
        answer = await client.call_tool("get_system_metrics", {})
    assert not answer.is_error and "node:9100" in answer.content[0].text and missing in answer.content[0].text


async def test_a_time_range_that_is_not_known_is_refused_and_not_answered_with_another(prometheus, monkeypatch):
    asked = AsyncMock(return_value=[])
    monkeypatch.setattr(prometheus, "query_range_series", asked)
    async with Client(prometheus.app) as client:
        refused = await client.call_tool("query_range", {"query": "up", "duration": "2h"})
        answered = await client.call_tool("query_range", {"query": "up", "duration": "6h"})
    assert refused.is_error
    assert not answered.is_error and asked.await_count == 1 and asked.await_args.args[1] == 6
    with pytest.raises(ValueError, match="15m, 1h, 6h, 1d, 7d"):
        await prometheus.render_query_range("up", "2h", "15s")


async def test_a_document_that_was_stored_in_part_is_reported_as_such(knowledge):
    stored = {"success": True, "document_id": "d-1", "message": "Document partly added: 2 of 5 chunks"}
    reply = MagicMock(json=MagicMock(return_value=stored))
    knowledge._get_client = AsyncMock(return_value=MagicMock(post=AsyncMock(return_value=reply)))
    async with Client(knowledge.server) as client:
        answer = await client.call_tool("add_knowledge", {"content": "The relay restarts at three."})
    assert "2 of 5 chunks" in answer.content[0].text and "d-1" in answer.content[0].text


async def test_a_vector_search_without_a_query_asks_the_backend_nothing(knowledge):
    knowledge._get_client = AsyncMock()
    async with Client(knowledge.server) as client:
        answer = await client.call_tool("vector_search", {})
    assert answer.is_error
    knowledge._get_client.assert_not_awaited()


async def test_the_prometheus_resource_can_be_read(prometheus, monkeypatch):
    metrics = AsyncMock(return_value=[TextContent(type="text", text="all quiet")])
    monkeypatch.setattr(prometheus, "get_system_metrics", metrics)
    async with Client(prometheus.app) as client:
        (resource,) = (await client.list_resources()).resources
        read = await client.read_resource(str(resource.uri))
    assert read.contents[0].text == "all quiet"
