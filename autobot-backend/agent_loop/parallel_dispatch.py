# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which tool batches the agent loop may run side by side (#24407).

The loop runs its gates (repetition, forbidden work, config protection, fact forcing, approval) over the whole
batch before it gets here. This module adds what running side by side needs on top: only tools that read and
nothing else, none that needs approval, and one call per tool name, because results are keyed by that name.
Everything else runs one at a time, as it always has. The setting ``enable_parallel_tools`` is off by default.
"""

from __future__ import annotations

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


async def run_read_only_batch(
    executor: ParallelToolExecutor, tools: list[dict[str, Any]], task_id: str | None
) -> dict[str, Any] | None:
    """Results by tool name, or ``None`` when the batch must run one at a time."""
    names = [tool.get("tool_name", "") for tool in tools]
    if len(tools) < 2 or len(set(names)) != len(names) or not all(_reads_only(name) for name in names):
        return None
    if not all(isinstance(_arguments(tool), dict) for tool in tools):
        return None
    calls = create_tool_calls([{"tool_name": n, "arguments": _arguments(t)} for n, t in zip(names, tools)])
    results = await executor.execute_batch(calls, task_id=task_id)
    return {call.tool_name: results[call.call_id] for call in calls if call.call_id in results}
