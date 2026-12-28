# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The tool-call and tool-group budgets have one home: ``autobot_shared.tool_timeouts`` (#19729).

The agent loop and the parallel tool executor each restated 30000 / 60000 ms as literals.
Both now default to the shared constants, and an env override reaches both.
"""

import contextlib
import importlib

import pytest

from agent_loop.types import AgentLoopConfig
from autobot_shared import tool_timeouts
from tools.parallel.executor import ParallelExecutorConfig


def test_both_modules_resolve_to_the_same_shared_budgets() -> None:
    loop, executor = AgentLoopConfig(), ParallelExecutorConfig()
    assert loop.tool_timeout_ms == executor.per_call_timeout_ms == tool_timeouts.TOOL_CALL_TIMEOUT_MS
    assert loop.iteration_timeout_ms == executor.group_timeout_ms == tool_timeouts.TOOL_GROUP_TIMEOUT_MS


def test_the_defaults_are_the_values_both_modules_used_to_hardcode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUTOBOT_TOOL_CALL_TIMEOUT_MS", raising=False)
    monkeypatch.delenv("AUTOBOT_TOOL_GROUP_TIMEOUT_MS", raising=False)
    try:
        fresh = importlib.reload(tool_timeouts)
        assert (fresh.TOOL_CALL_TIMEOUT_MS, fresh.TOOL_GROUP_TIMEOUT_MS) == (30000, 60000)
    finally:
        monkeypatch.undo()
        importlib.reload(tool_timeouts)


def test_the_env_overrides_the_budgets_and_the_group_is_clamped_to_the_call_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTOBOT_TOOL_CALL_TIMEOUT_MS", "4500")
    monkeypatch.setenv("AUTOBOT_TOOL_GROUP_TIMEOUT_MS", "0")
    try:
        fresh = importlib.reload(tool_timeouts)
        assert (fresh.TOOL_CALL_TIMEOUT_MS, fresh.TOOL_GROUP_TIMEOUT_MS) == (4500, 4500)
    finally:
        monkeypatch.undo()
        importlib.reload(tool_timeouts)


_FIELDS = {
    "agent_loop/types.py": ("AgentLoopConfig", {"tool_timeout_ms", "iteration_timeout_ms"}),
    "tools/parallel/executor.py": ("ParallelExecutorConfig", {"per_call_timeout_ms", "group_timeout_ms"}),
}


def literal_budget_fields(source: str, cls: str, fields: set[str]) -> list[str]:
    """Budget fields of *cls* in *source* whose default is a numeric literal."""
    import ast

    body = next(n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ClassDef) and n.name == cls).body
    return [
        n.target.id
        for n in body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id in fields
        if isinstance(n.value, ast.Constant) and isinstance(n.value.value, int)
    ]


@pytest.mark.parametrize("rel", sorted(_FIELDS))
def test_neither_module_restates_a_budget_as_a_literal(rel: str) -> None:
    from pathlib import Path

    cls, fields = _FIELDS[rel]
    source = (Path(__file__).resolve().parents[1] / rel).read_text(encoding="utf-8")
    assert literal_budget_fields(source, cls, fields) == []


def test_the_literal_detector_sees_a_restated_budget() -> None:
    source = "class ParallelExecutorConfig:\n    per_call_timeout_ms: int = 30000\n    group_timeout_ms: int = X\n"
    assert literal_budget_fields(source, "ParallelExecutorConfig", {"per_call_timeout_ms", "group_timeout_ms"}) == [
        "per_call_timeout_ms"
    ]


def test_directly_built_executor_config_clamps_group_budget_and_warns(caplog) -> None:
    """#19900: a caller-built config cannot reintroduce the group-cancels-call bug."""
    with caplog.at_level("WARNING"):
        cfg = ParallelExecutorConfig(per_call_timeout_ms=4500, group_timeout_ms=0)
    assert cfg.group_timeout_ms == 4500
    assert any("group_timeout_ms" in r.getMessage() for r in caplog.records)


def test_executor_config_group_budget_needing_no_clamp_is_untouched(caplog) -> None:
    with caplog.at_level("WARNING"):
        cfg = ParallelExecutorConfig(per_call_timeout_ms=4500, group_timeout_ms=9000)
    assert cfg.group_timeout_ms == 9000
    assert not [r for r in caplog.records if "group_timeout_ms" in r.getMessage()]


def test_clamp_group_timeout_is_the_single_rule() -> None:
    assert tool_timeouts.clamp_group_timeout(4500, 0) == 4500
    assert tool_timeouts.clamp_group_timeout(4500, 4500) == 4500
    assert tool_timeouts.clamp_group_timeout(4500, 9000) == 9000


# --- #17469: the three AgentLoopConfig budgets are enforced by agent_loop/timeouts.py ---


async def _hang() -> None:
    import asyncio

    await asyncio.sleep(30)


def _tiny_config(**ms: int) -> AgentLoopConfig:
    return AgentLoopConfig(**ms)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("runner", "field", "budget"),
    [
        ("bounded_iteration", "iteration_timeout_ms", "iteration"),
        ("bounded_task", "total_task_timeout_ms", "total_task"),
    ],
)
async def test_iteration_and_total_budgets_fire(runner: str, field: str, budget: str) -> None:
    """#17469: a hung iteration or task is cancelled and raises, naming the budget."""
    from agent_loop import timeouts

    with pytest.raises(timeouts.AgentLoopTimeout) as exc:
        await getattr(timeouts, runner)(_hang(), _tiny_config(**{field: 20}))
    assert exc.value.budget == budget and exc.value.limit_ms == 20


@pytest.mark.asyncio
async def test_tool_budget_fires_and_names_the_tool() -> None:
    from agent_loop import timeouts

    with pytest.raises(timeouts.AgentLoopTimeout, match="tool=slow_tool") as exc:
        await timeouts.bounded_tool(_hang(), _tiny_config(tool_timeout_ms=20), "slow_tool")
    assert exc.value.budget == "tool"


@pytest.mark.asyncio
async def test_a_call_inside_its_budget_returns_its_value() -> None:
    from agent_loop import timeouts

    async def quick() -> str:
        return "ok"

    assert await timeouts.bounded_tool(quick(), _tiny_config(), "t") == "ok"


@pytest.mark.asyncio
async def test_sequential_loop_reports_the_tool_timeout_cause_like_the_parallel_path() -> None:
    """The loop's sequential path catches the timeout and records a failed tool result."""
    from unittest.mock import MagicMock, patch

    from agent_loop.loop import AgentLoop

    loop = AgentLoop(event_stream=MagicMock(), config=_tiny_config(tool_timeout_ms=20, enable_parallel_tools=False))
    loop._dispatch_tool = lambda tool: _hang()
    gates = {
        "_check_tool_call_repetition": None,
        "_check_forbidden": {},
        "_check_config_protection": {},
        "_check_fact_forcing": {},
        "_check_approvals": {},
        "_think_before_tools": None,
    }
    with contextlib.ExitStack() as stack:
        for name, value in gates.items():
            stack.enter_context(patch.object(AgentLoop, name, return_value=value))
        out = await loop._execute_tools([{"tool_name": "slow"}])
    assert out == {"slow": {"error": tool_timeouts.tool_timeout_message("slow", 20)}}
    assert out["slow"]["error"] == "Tool slow timed out after 20ms"


def test_total_budget_default_is_env_backed_and_not_a_literal() -> None:
    from pathlib import Path

    assert tool_timeouts.TOTAL_TASK_TIMEOUT_MS == AgentLoopConfig().total_task_timeout_ms
    source = (Path(__file__).resolve().parents[1] / "agent_loop/types.py").read_text(encoding="utf-8")
    assert "total_task_timeout_ms: int = 600000" not in source


# --- #17469 review fixes: human waits, error path, outer cancel ---


@pytest.mark.asyncio
async def test_a_human_wait_longer_than_the_iteration_budget_does_not_time_out_the_iteration() -> None:
    """The approval (up to approval_timeout_seconds) outlasts the raw iteration budget; the iteration survives."""
    import asyncio

    from agent_loop import timeouts

    @timeouts.pauses_iteration_budget
    async def approval() -> bool:
        await asyncio.sleep(0.25)
        return True

    async def iteration() -> str:
        assert await approval()
        return "done"

    cfg = _tiny_config(iteration_timeout_ms=100)
    assert cfg.iteration_timeout_ms / 1000 < 0.25 < cfg.approval_timeout_seconds
    assert await timeouts.bounded_iteration(iteration(), cfg) == "done"


@pytest.mark.asyncio
async def test_the_iteration_clock_restarts_with_the_time_left_after_a_human_wait() -> None:
    import asyncio

    from agent_loop import timeouts

    @timeouts.pauses_iteration_budget
    async def approval() -> None:
        await asyncio.sleep(0.15)

    async def iteration() -> None:
        await approval()
        await asyncio.sleep(30)

    with pytest.raises(timeouts.AgentLoopTimeout) as exc:
        await timeouts.bounded_iteration(iteration(), _tiny_config(iteration_timeout_ms=50))
    assert exc.value.budget == "iteration"


@pytest.mark.asyncio
async def test_a_human_wait_outliving_its_iteration_scope_resumes_without_error() -> None:
    """A child task awaiting ask_human can outlive the iteration; its resume must not touch the closed scope."""
    import asyncio

    from agent_loop import timeouts

    release = asyncio.Event()

    @timeouts.pauses_iteration_budget
    async def late_wait() -> str:
        await release.wait()
        return "answered"

    async def iteration() -> asyncio.Task:
        task = asyncio.ensure_future(late_wait())
        await asyncio.sleep(0)  # the child enters its pause while the scope is still open
        return task

    child = await timeouts.bounded_iteration(iteration(), _tiny_config(iteration_timeout_ms=1000))
    release.set()
    assert await child == "answered"


@pytest.mark.asyncio
async def test_a_human_wait_starting_after_its_iteration_scope_closed_completes_without_error() -> None:
    """An orphaned child can START a human wait after the scope exited; pause must not reschedule it."""
    import asyncio

    from agent_loop import timeouts
    from autobot_shared.eventually import eventually

    release = asyncio.Event()
    wait_started = asyncio.Event()

    @timeouts.pauses_iteration_budget
    async def late_wait() -> str:
        wait_started.set()
        await release.wait()
        return "answered"

    async def iteration() -> asyncio.Task:
        async def orphan() -> str:
            await asyncio.sleep(0.05)  # starts its wait only after the iteration scope has exited
            return await late_wait()

        return asyncio.ensure_future(orphan())

    child = await timeouts.bounded_iteration(iteration(), _tiny_config(iteration_timeout_ms=1000))
    await eventually(wait_started.is_set, watch=child)
    release.set()
    assert await child == "answered"


def test_only_the_human_wait_pauses_the_iteration_budget_not_the_whole_gate() -> None:
    """The pause sits on the answer / approval-response wait; delivery and cleanup stay inside the budget (#17469)."""
    import inspect

    from agent_loop.loop import AgentLoop

    assert not hasattr(AgentLoop._request_approval, "__wrapped__")
    assert not hasattr(AgentLoop.ask_human, "__wrapped__")
    assert "await_human(" in inspect.getsource(AgentLoop._request_approval)
    assert "await_human(" in inspect.getsource(AgentLoop._wait_for_answer)


@pytest.mark.asyncio
async def test_await_human_excludes_only_the_wait_and_slow_delivery_still_times_out() -> None:
    import asyncio

    from agent_loop import timeouts

    async def answered_slowly() -> str:
        await asyncio.sleep(0.25)
        return "yes"

    async def waits_only() -> str:
        return await timeouts.await_human(answered_slowly())

    async def slow_delivery_then_wait() -> str:
        await asyncio.sleep(0.25)  # publishing the question took longer than the iteration budget
        return await timeouts.await_human(answered_slowly())

    cfg = _tiny_config(iteration_timeout_ms=100)
    assert await timeouts.bounded_iteration(waits_only(), cfg) == "yes"
    with pytest.raises(timeouts.AgentLoopTimeout) as exc:
        await timeouts.bounded_iteration(slow_delivery_then_wait(), cfg)
    assert exc.value.budget == "iteration"


@pytest.mark.asyncio
@pytest.mark.parametrize("runner", ["bounded_iteration", "bounded_task", "bounded_tool"])
async def test_an_outer_cancel_stays_cancelled_error_and_is_not_a_timeout(runner: str) -> None:
    import asyncio

    from agent_loop import timeouts

    args = ("t",) if runner == "bounded_tool" else ()
    task = asyncio.ensure_future(getattr(timeouts, runner)(_hang(), _tiny_config(), *args))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_an_iteration_timeout_takes_the_iteration_error_path() -> None:
    """The timeout is recorded like any iteration error instead of killing the task."""
    from unittest.mock import AsyncMock, MagicMock

    from agent_loop import timeouts
    from agent_loop.loop import AgentLoop

    loop = AgentLoop(event_stream=MagicMock(), config=_tiny_config(iteration_timeout_ms=20))
    loop._current_context = MagicMock()
    loop._execute_iteration_phases = lambda result: _hang()
    loop._handle_iteration_error = AsyncMock(return_value=True)
    result = await loop._run_iteration()
    (error,) = loop._handle_iteration_error.await_args.args
    assert isinstance(error, timeouts.AgentLoopTimeout) and error.budget == "iteration"
    assert result.should_continue is True and "iteration budget" in result.error
    loop._current_context.add_error.assert_called_once_with(result.error)


def test_an_iteration_timeout_is_a_retryable_not_fatal_error() -> None:
    from agent_loop.timeouts import AgentLoopTimeout
    from autobot_shared.error_boundaries import CRITICAL_ERROR_TYPES, ErrorSeverity, classify_error

    err = AgentLoopTimeout("iteration", 20)
    assert not isinstance(err, CRITICAL_ERROR_TYPES)
    assert classify_error(err) is ErrorSeverity.LOW
