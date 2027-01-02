# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How the agent loop keys a batch's results, and which batches it may run side by side (#24407, #24415).

Every call keeps its own result. A result is keyed by the tool's name; where one batch names a tool more than
once, each of those calls is keyed by the name and the call's id (:func:`keyed_calls`, :func:`result_key`).

The loop runs its gates (repetition, forbidden work, config protection, fact forcing, approval) over the whole
batch before it gets here. This module adds what running side by side needs on top: only tools that read and
nothing else, and none that needs approval. Everything else runs one at a time, as it always has. The setting
``enable_parallel_tools`` is off by default.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from autobot_shared.tool_catalogue import SENSITIVE_TOOLS, ToolEffect, has_effect, match_tool_name
from tools.parallel.executor import ParallelToolExecutor, create_tool_calls

_NOT_SIDE_BY_SIDE = ToolEffect.MUTATING | ToolEffect.DESTRUCTIVE


def _reads_only(name: str) -> bool:
    """Catalogued as reading, with no other effect and no approval; an unknown tool is not."""
    if match_tool_name(name, SENSITIVE_TOOLS) is not None:
        return False
    return has_effect(name, ToolEffect.READ) and not has_effect(name, _NOT_SIDE_BY_SIDE)


def _arguments(tool: dict[str, Any]) -> Any:
    """The arguments under the same keys, in the same order, as the approval check reads them."""
    return tool.get("args", tool.get("arguments", tool.get("parameters", {})))


def keyed_calls(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The calls of one batch, each that shares its tool's name carrying its own ``result_key``.

    The key is the name and the call's id; the call's place in the batch stands in for a missing id, and is added
    to a repeated one. A call that already has a key keeps it, so a part of a keyed batch keys the same.
    """
    names = Counter(tool.get("tool_name", "unknown") for tool in tools)
    taken = set(names) | {tool["result_key"] for tool in tools if "result_key" in tool}
    keyed = []
    for position, tool in enumerate(tools, 1):
        name = tool.get("tool_name", "unknown")
        if "result_key" not in tool and names[name] > 1:
            key = f"{name}#{tool.get('id') or tool.get('call_id') or position}"
            while key in taken:
                key = f"{key}.{position}"
            taken.add(key)
            tool = {**tool, "result_key": key}
        keyed.append(tool)
    return keyed


def result_key(tool: dict[str, Any]) -> str:
    """The key *tool*'s result is held under."""
    return tool.get("result_key") or tool.get("tool_name", "unknown")


async def run_read_only_batch(
    executor: ParallelToolExecutor, tools: list[dict[str, Any]], task_id: str | None
) -> dict[str, Any] | None:
    """Results by :func:`result_key`, or ``None`` when the batch must run one at a time."""
    tools = keyed_calls(tools)
    names = [tool.get("tool_name", "") for tool in tools]
    if len(tools) < 2 or not all(_reads_only(name) for name in names):
        return None
    if not all(isinstance(_arguments(tool), dict) for tool in tools):
        return None
    calls = create_tool_calls([{"tool_name": n, "arguments": _arguments(t)} for n, t in zip(names, tools)])
    results = await executor.execute_batch(calls, task_id=task_id)
    return {result_key(t): results[call.call_id] for t, call in zip(tools, calls) if call.call_id in results}
