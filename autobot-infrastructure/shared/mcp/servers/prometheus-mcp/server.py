#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Prometheus MCP Server
Provides agents with access to Prometheus metrics data
"""

import asyncio
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, List

import aiohttp
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListResourcesResult,
    ListToolsResult,
    ReadResourceRequestParams,
    ReadResourceResult,
    Resource,
    TextContent,
    TextResourceContents,
    Tool,
)

# The instant and range queries are the canonical client's (#18964); `autobot_shared` is the repo-root package.
_REPO_ROOT = Path(__file__).resolve().parents[5]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from autobot_shared.http_client import close_http_client, get_http_client  # noqa: E402
from autobot_shared.monitoring.prometheus_query import query_instant, query_range_series  # noqa: E402
from autobot_shared.network_constants import ServiceURLs  # noqa: E402

# Prometheus configuration: the registry env var, else the SSOT monitoring node (#639, #17440).
PROMETHEUS_URL = os.getenv("AUTOBOT_PROMETHEUS_URL", "") or ServiceURLs.PROMETHEUS_API


def _answered(data: Any, query: str) -> Any:
    """*data*, unless it is None: the shared client's word for "no answer", not "no data" (#24177)."""
    if data is None:
        raise RuntimeError(f"Prometheus did not answer the query: {query}")
    return data


async def _query_instant(query: str) -> dict[str, Any]:
    """The current value of *query*; no answer is an error."""
    return _answered(await query_instant(query, base_url=PROMETHEUS_URL), query)


async def _query_range_series(query: str, hours: float, step: str) -> List[dict[str, Any]]:
    """The series of *query* over the last *hours*; no answer is an error."""
    return _answered(await query_range_series(query, hours, step, base_url=PROMETHEUS_URL), query)


#: The time ranges ``query_range`` answers; any other is refused, not answered with another range.
_DURATIONS = {
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "1d": timedelta(days=1),
    "7d": timedelta(days=7),
}

# Tool definitions extracted as module-level constant (#639)
_PROMQL_QUERY_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": ("PromQL query expression " "(e.g., 'autobot_cpu_usage_percent', 'node_load1')"),
        }
    },
    "required": ["query"],
}

_RANGE_QUERY_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "PromQL query expression"},
        "duration": {
            "type": "string",
            "description": "How far back to look",
            "enum": list(_DURATIONS),
            "default": "1h",
        },
        "step": {
            "type": "string",
            "description": "Query resolution step (e.g., '15s', '1m')",
            "default": "15s",
        },
    },
    "required": ["query"],
}

_VM_METRICS_SCHEMA = {
    "type": "object",
    "properties": {
        "vm_ip": {
            "type": "string",
            "description": "VM IP address (e.g., '10.0.0.2')",
        }
    },
    "required": ["vm_ip"],
}

_FILTER_SCHEMA = {
    "type": "object",
    "properties": {
        "filter": {
            "type": "string",
            "description": "Optional filter pattern (e.g., 'autobot_', 'node_')",
            "default": "",
        }
    },
}

_EMPTY_SCHEMA = {"type": "object", "properties": {}}


def _tools() -> List[Tool]:
    """List available Prometheus query tools."""
    return [
        Tool(
            name="query_metric",
            description="Query current value of a Prometheus metric",
            inputSchema=_PROMQL_QUERY_SCHEMA,
        ),
        Tool(
            name="query_range",
            description="Query metric values over a time range",
            inputSchema=_RANGE_QUERY_SCHEMA,
        ),
        Tool(
            name="get_system_metrics",
            description="Get current system metrics for all machines (CPU, memory, load)",
            inputSchema=_EMPTY_SCHEMA,
        ),
        Tool(
            name="get_service_health",
            description="Get health status of all AutoBot services",
            inputSchema=_EMPTY_SCHEMA,
        ),
        Tool(
            name="get_vm_metrics",
            description="Get detailed metrics for a specific VM",
            inputSchema=_VM_METRICS_SCHEMA,
        ),
        Tool(
            name="list_available_metrics",
            description="List all available Prometheus metrics with descriptions",
            inputSchema=_FILTER_SCHEMA,
        ),
    ]


async def _dispatch_tool_call(name: str, arguments: dict[str, Any]) -> List[TextContent]:
    """Run the tool called *name*."""

    if name == "query_metric":
        return await query_metric(arguments["query"])

    elif name == "query_range":
        duration = arguments.get("duration", "1h")
        step = arguments.get("step", "15s")
        return await render_query_range(arguments["query"], duration, step)

    elif name == "get_system_metrics":
        return await get_system_metrics()

    elif name == "get_service_health":
        return await get_service_health()

    elif name == "get_vm_metrics":
        return await get_vm_metrics(arguments["vm_ip"])

    elif name == "list_available_metrics":
        filter_pattern = arguments.get("filter", "")
        return await list_available_metrics(filter_pattern)

    else:
        raise ValueError(f"Unknown tool: {name}")


async def query_metric(query: str) -> List[TextContent]:
    """Query current metric value."""
    data = await _query_instant(query)

    if not data or not data.get("result"):
        return [TextContent(type="text", text=f"No data found for query: {query}")]

    results = []
    for result in data["result"]:
        metric = result["metric"]
        value = result["value"][1]
        result["value"][0]

        # Format metric labels
        labels = ", ".join([f"{k}={v}" for k, v in metric.items() if k != "__name__"])
        metric_name = metric.get("__name__", query)

        results.append(f"{metric_name}{{{labels}}}: {value}")

    return [TextContent(type="text", text=f"Query: {query}\n\nResults:\n" + "\n".join(results))]


async def render_query_range(query: str, duration: str, step: str) -> List[TextContent]:
    """Render the ``query_range`` MCP tool: the last points of each series as text."""
    if duration not in _DURATIONS:
        raise ValueError(f"Unknown duration '{duration}'; use one of: {', '.join(_DURATIONS)}")
    series_list = await _query_range_series(query, _DURATIONS[duration].total_seconds() / 3600, step)

    if not series_list:
        return [TextContent(type="text", text=f"No data found for query: {query}")]

    results = []
    for result in series_list:
        metric = result["metric"]
        values = result.get("values", [])

        labels = ", ".join([f"{k}={v}" for k, v in metric.items() if k != "__name__"])
        metric_name = metric.get("__name__", query)

        # Format time series
        series = f"\n{metric_name}{{{labels}}}:\n"
        for timestamp, value in values[-10:]:  # Last 10 points
            dt = datetime.fromtimestamp(timestamp)
            series += f"  {dt.strftime('%H:%M:%S')}: {value}\n"

        results.append(series)

    return [
        TextContent(
            type="text",
            text=f"Query: {query}\nDuration: {duration}\nStep: {step}\n" + "\n".join(results),
        )
    ]


def _percent(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.1f}%"


async def get_system_metrics() -> List[TextContent]:
    """Get system metrics for all machines."""

    # Query all VMs
    load_data = await _query_instant("node_load1")
    cpu_data = await _query_instant("100 - (avg by (instance) (rate(node_cpu_seconds_total{mode='idle'}[5m])) * 100)")
    memory_data = await _query_instant("(1 - (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)) * 100")

    if not any(data and data.get("result") for data in (load_data, cpu_data, memory_data)):
        return [
            TextContent(
                type="text",
                text="No system metrics available. Node exporters may not be running.",
            )
        ]

    output = "System Metrics (All Machines)\n" + "=" * 50 + "\n\n"

    # Build VM map
    vms = {}

    # Load averages
    for result in load_data.get("result", []) if load_data else []:
        instance = result["metric"]["instance"]
        load = float(result["value"][1])
        vms.setdefault(instance, {})["load"] = load

    # CPU usage
    for result in cpu_data.get("result", []) if cpu_data else []:
        instance = result["metric"]["instance"]
        cpu = float(result["value"][1])
        vms.setdefault(instance, {})["cpu"] = cpu

    # Memory usage
    for result in memory_data.get("result", []) if memory_data else []:
        instance = result["metric"]["instance"]
        memory = float(result["value"][1])
        vms.setdefault(instance, {})["memory"] = memory

    # Format output
    for instance, metrics in sorted(vms.items()):
        output += f"VM: {instance}\n"
        output += f"  Load (1m): {metrics.get('load', 'N/A')}\n"
        output += f"  CPU: {_percent(metrics.get('cpu'))}\n"
        output += f"  Memory: {_percent(metrics.get('memory'))}\n\n"

    return [TextContent(type="text", text=output)]


async def get_service_health() -> List[TextContent]:
    """Get AutoBot service health status."""

    # Query service status
    backend_up = await _query_instant('up{job="autobot-backend"}')

    output = "Service Health Status\n" + "=" * 50 + "\n\n"

    if backend_up and backend_up.get("result"):
        for result in backend_up["result"]:
            service = result["metric"].get("service", "unknown")
            status = "UP" if result["value"][1] == "1" else "DOWN"
            output += f"AutoBot Backend ({service}): {status}\n"
    else:
        output += "AutoBot Backend: No data\n"

    # Query node exporters
    node_up = await _query_instant('up{job="node"}')
    if node_up and node_up.get("result"):
        output += "\nNode Exporters:\n"
        for result in node_up["result"]:
            instance = result["metric"]["instance"]
            status = "UP" if result["value"][1] == "1" else "DOWN"
            output += f"  {instance}: {status}\n"

    return [TextContent(type="text", text=output)]


async def get_vm_metrics(vm_ip: str) -> List[TextContent]:
    """Get detailed metrics for a specific VM."""

    # Query metrics for this VM
    instance_filter = f'instance=~"{vm_ip}:.*"'
    load = await _query_instant(f"node_load1{{{instance_filter}}}")
    cpu = await _query_instant(
        f"100 - (avg by (instance) " f'(rate(node_cpu_seconds_total{{mode="idle",{instance_filter}}}[5m])) * 100)'
    )
    memory = await _query_instant(
        f"(1 - (node_memory_MemAvailable_bytes{{{instance_filter}}} / "
        f"node_memory_MemTotal_bytes{{{instance_filter}}})) * 100"
    )
    disk = await _query_instant(
        f'(1 - (node_filesystem_avail_bytes{{{instance_filter},fstype!="tmpfs"}} / '
        f'node_filesystem_size_bytes{{{instance_filter},fstype!="tmpfs"}})) * 100'
    )

    output = f"VM Metrics: {vm_ip}\n" + "=" * 50 + "\n\n"

    if load and load.get("result"):
        output += f"Load Average: {load['result'][0]['value'][1]}\n"

    if cpu and cpu.get("result"):
        output += f"CPU Usage: {float(cpu['result'][0]['value'][1]):.1f}%\n"

    if memory and memory.get("result"):
        output += f"Memory Usage: {float(memory['result'][0]['value'][1]):.1f}%\n"

    if disk and disk.get("result"):
        for result in disk["result"]:
            mountpoint = result["metric"].get("mountpoint", "unknown")
            usage = float(result["value"][1])
            output += f"Disk ({mountpoint}): {usage:.1f}%\n"

    if output.count("\n") <= 3:
        output += "\nNo metrics available for this VM."

    return [TextContent(type="text", text=output)]


async def list_available_metrics(filter_pattern: str) -> List[TextContent]:
    """List all available metrics."""

    # Query label values for __name__ (all metric names)
    try:
        async with get_http_client().tracked_request(
            "GET",
            f"{PROMETHEUS_URL}/api/v1/label/__name__/values",
            timeout=aiohttp.ClientTimeout(total=10),
            suppress_error_log=True,  # the failure reaches the caller as a tool error
        ) as response:
            if response.status != 200:
                raise RuntimeError("Prometheus did not return the list of metrics")

            data = await response.json()
            if data.get("status") != "success":
                raise RuntimeError("Prometheus did not return the list of metrics")

            metrics = data.get("data", [])

            # Filter if pattern provided
            if filter_pattern:
                metrics = [m for m in metrics if filter_pattern in m]

            # Categorize metrics
            autobot_metrics = [m for m in metrics if m.startswith("autobot_")]
            node_metrics = [m for m in metrics if m.startswith("node_")]
            other_metrics = [m for m in metrics if not m.startswith("autobot_") and not m.startswith("node_")]

            output = "Available Prometheus Metrics\n" + "=" * 50 + "\n\n"

            if autobot_metrics:
                output += f"AutoBot Metrics ({len(autobot_metrics)}):\n"
                for metric in sorted(autobot_metrics)[:20]:
                    output += f"  - {metric}\n"
                if len(autobot_metrics) > 20:
                    output += f"  ... and {len(autobot_metrics) - 20} more\n"
                output += "\n"

            if node_metrics:
                output += f"Node/System Metrics ({len(node_metrics)}):\n"
                for metric in sorted(node_metrics)[:20]:
                    output += f"  - {metric}\n"
                if len(node_metrics) > 20:
                    output += f"  ... and {len(node_metrics) - 20} more\n"
                output += "\n"

            if other_metrics and not filter_pattern:
                output += f"Other Metrics ({len(other_metrics)}):\n"
                for metric in sorted(other_metrics)[:10]:
                    output += f"  - {metric}\n"
                if len(other_metrics) > 10:
                    output += f"  ... and {len(other_metrics) - 10} more\n"

            return [TextContent(type="text", text=output)]

    except Exception as e:
        raise RuntimeError(f"Error fetching metrics: {e}") from e


def _resources() -> List[Resource]:
    """List available resources."""
    return [
        Resource(
            uri="prometheus://current_metrics",
            name="Current System Metrics",
            description="Real-time view of all system metrics",
            mimeType="text/plain",
        )
    ]


async def _resource_text(uri: str) -> str:
    """The content of the resource at *uri*."""
    if uri == "prometheus://current_metrics":
        result = await get_system_metrics()
        return result[0].text

    raise ValueError(f"Unknown resource: {uri}")


async def _on_list_tools(_context: Any, _params: Any) -> ListToolsResult:
    """Answer ``tools/list``."""
    return ListToolsResult(tools=_tools())


async def _on_call_tool(_context: Any, params: CallToolRequestParams) -> CallToolResult:
    """Answer ``tools/call``; a failure is marked as one, so the client need not read it out of the text."""
    try:
        return CallToolResult(content=await _dispatch_tool_call(params.name, params.arguments or {}))
    except Exception as e:
        text = f"Error executing {params.name}: {type(e).__name__}: {e}"
        return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


async def _on_list_resources(_context: Any, _params: Any) -> ListResourcesResult:
    """Answer ``resources/list``."""
    return ListResourcesResult(resources=_resources())


async def _on_read_resource(_context: Any, params: ReadResourceRequestParams) -> ReadResourceResult:
    """Answer ``resources/read``."""
    uri = str(params.uri)
    text = await _resource_text(uri)
    return ReadResourceResult(contents=[TextResourceContents(uri=uri, mimeType="text/plain", text=text)])


app = Server(
    "prometheus-mcp",
    on_list_tools=_on_list_tools,
    on_call_tool=_on_call_tool,
    on_list_resources=_on_list_resources,
    on_read_resource=_on_read_resource,
)


async def main():
    """Run the MCP server."""
    try:
        async with stdio_server() as (read_stream, write_stream):
            await app.run(read_stream, write_stream, app.create_initialization_options())
    finally:
        await close_http_client()


if __name__ == "__main__":
    asyncio.run(main())
