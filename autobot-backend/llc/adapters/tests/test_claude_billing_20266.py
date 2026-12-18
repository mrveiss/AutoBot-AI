# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The adapter reports how a run was billed, from the stream's init event (#20266)."""

import json
import time
from unittest.mock import AsyncMock, patch

import pytest

from llc.adapters.base import BILLING_API, BILLING_SUBSCRIPTION
from llc.adapters.claude_code_adapter import ClaudeCodeAdapter, _output_path, _state_path
from llc.adapters.claude_code_subscription_adapter import ClaudeCodeSubscriptionAdapter
from llc.adapters.subprocess_support import IDENTITY_MISMATCH_REASON
from llc.models.enums import LLCRunStatus

from .conftest import scoped_os_kill


def _init(source) -> dict:
    event = {"type": "system", "subtype": "init", "session_id": "s", "model": "claude-sonnet-4-6", "tools": ["Bash"]}
    if source is not None:
        event["apiKeySource"] = source
    return event


_SUCCESS = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "num_turns": 3,
    "result": "done",
    "total_cost_usd": 0.42,
    "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 5},
}
_TURN_LIMIT = dict(_SUCCESS, subtype="error_max_turns", is_error=False)


async def _status(tmp_path, events: list[dict], adapter):
    run_id = "4002/session-20266"
    output_file = _output_path(str(tmp_path), "agent-bill", run_id)
    with open(output_file, "w", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(e) + "\n" for e in events))
    state = {"pid": 4002, "session_id": "s", "agent_id": "agent-bill", "output_file": output_file}
    state.update(started_at=time.time(), timeout_seconds=3600)
    with open(_state_path(str(tmp_path), run_id), "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    cfg = {"agent_id": "agent-bill", "adapter_config": {"output_dir": str(tmp_path)}}
    with (
        scoped_os_kill(4002, side_effect=ProcessLookupError()),
        patch("llc.adapters.claude_code_adapter.get_async_redis_client", new_callable=AsyncMock, return_value=None),
    ):
        return await adapter.status(cfg, run_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter_cls", [ClaudeCodeAdapter, ClaudeCodeSubscriptionAdapter])
async def test_login_without_api_key_reports_subscription(tmp_path, adapter_cls) -> None:
    result = await _status(tmp_path, [_init("none"), _SUCCESS], adapter_cls())
    assert (result.status, result.billing) == (LLCRunStatus.COMPLETED, BILLING_SUBSCRIPTION)
    assert (result.tokens_in, result.tokens_out) == (100, 5)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["ANTHROPIC_API_KEY", "apiKeyHelper", "/login managed key"])
async def test_api_key_reports_api(tmp_path, source) -> None:
    result = await _status(tmp_path, [_init(source), _SUCCESS], ClaudeCodeAdapter())
    assert result.billing == BILLING_API


@pytest.mark.asyncio
@pytest.mark.parametrize("events", [[_SUCCESS], [_init(None), _SUCCESS], [_init(7), _SUCCESS]])
async def test_unknown_billing_stays_none(tmp_path, events) -> None:
    result = await _status(tmp_path, events, ClaudeCodeAdapter())
    assert result.status == LLCRunStatus.COMPLETED and result.billing is None


@pytest.mark.asyncio
async def test_turn_limit_run_is_failed_with_billing_and_tokens(tmp_path) -> None:
    result = await _status(tmp_path, [_init("none"), _TURN_LIMIT], ClaudeCodeAdapter())
    assert result.status == LLCRunStatus.FAILED
    assert (result.billing, result.tokens_in, result.tokens_out) == (BILLING_SUBSCRIPTION, 100, 5)


def test_init_line_longer_than_any_fixed_head_still_reads_billing(tmp_path) -> None:
    from llc.adapters.claude_result_failure import run_billing

    path = tmp_path / "out.jsonl"
    event = dict(_init("none"), tools=["t" * 100] * 5000)  # ~500 KB first line
    path.write_text(json.dumps(event) + "\n" + json.dumps(_SUCCESS) + "\n", encoding="utf-8")
    assert run_billing(str(path)) == BILLING_SUBSCRIPTION


async def _status_reused_pid(tmp_path, events: list[dict], adapter, stderr: str | None = None, redis=None):
    """Poll a run whose pid is alive but now belongs to another process (#21069)."""
    run_id = "4003/session-21069"
    output_file = _output_path(str(tmp_path), "agent-reuse", run_id)
    with open(output_file, "w", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(e) + "\n" for e in events))
    state = {"pid": 4003, "session_id": "s", "agent_id": "agent-reuse", "output_file": output_file}
    state.update(started_at=time.time(), timeout_seconds=3600, create_time=100.0)
    if stderr is not None:
        state["stderr_file"] = str(tmp_path / "err.log")
        with open(state["stderr_file"], "w", encoding="utf-8") as err_fh:
            err_fh.write(stderr)
    with open(_state_path(str(tmp_path), run_id), "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    cfg = {"agent_id": "agent-reuse", "adapter_config": {"output_dir": str(tmp_path)}}
    with (
        scoped_os_kill(4003, side_effect=ProcessLookupError()) as kill,
        patch("llc.adapters.subprocess_support._start_stamp", return_value=200.0),
        patch("llc.adapters.claude_code_adapter.get_async_redis_client", new_callable=AsyncMock, return_value=redis),
    ):
        result = await adapter.status(cfg, run_id)
    kill.assert_not_called()  # the reused pid is never signalled
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter_cls", [ClaudeCodeAdapter, ClaudeCodeSubscriptionAdapter])
async def test_reused_pid_without_result_is_failed_and_bills_nothing(tmp_path, adapter_cls) -> None:
    """#21069: identity mismatch + no result event -> FAILED, fixed reason, no usage to ingest."""
    result = await _status_reused_pid(tmp_path, [_init("none")], adapter_cls())
    assert result.status == LLCRunStatus.FAILED
    assert result.error == IDENTITY_MISMATCH_REASON
    assert (result.tokens_in, result.tokens_out) == (None, None)


@pytest.mark.asyncio
async def test_reused_pid_with_result_keeps_the_normal_parse(tmp_path) -> None:
    """#21069: the process finished and only its pid was reused -> COMPLETED with its usage."""
    result = await _status_reused_pid(tmp_path, [_init("none"), _SUCCESS], ClaudeCodeAdapter())
    assert result.status == LLCRunStatus.COMPLETED
    assert (result.tokens_in, result.tokens_out) == (100, 5)


@pytest.mark.asyncio
async def test_reused_pid_with_error_result_is_failed_by_the_normal_parse(tmp_path) -> None:
    """#21069: a recorded failing result still takes today's parse (its own reason, not the mismatch one)."""
    result = await _status_reused_pid(tmp_path, [_init("none"), _TURN_LIMIT], ClaudeCodeAdapter())
    assert result.status == LLCRunStatus.FAILED
    assert result.error != IDENTITY_MISMATCH_REASON


@pytest.mark.asyncio
async def test_reused_pid_with_rate_limit_event_and_no_result_is_rate_limited(tmp_path) -> None:
    """#21069: a recorded rate_limit_error without a result still reaches the backoff path."""
    events = [_init("none"), {"type": "error", "error": {"type": "rate_limit_error"}}]
    result = await _status_reused_pid(tmp_path, events, ClaudeCodeAdapter())
    assert result.status == LLCRunStatus.RATE_LIMITED


@pytest.mark.asyncio
async def test_reused_pid_with_invalid_session_stderr_clears_session_and_stays_failed(tmp_path) -> None:
    """#21069: the unresumable-session cleanup runs on the mismatch path; the run still ends FAILED."""
    redis = AsyncMock()
    stderr = "No conversation found with session ID: abc"
    result = await _status_reused_pid(tmp_path, [_init("none")], ClaudeCodeAdapter(), stderr=stderr, redis=redis)
    redis.delete.assert_awaited_once()
    assert (result.status, result.error) == (LLCRunStatus.FAILED, IDENTITY_MISMATCH_REASON)


@pytest.mark.asyncio
async def test_result_written_after_settlement_does_not_turn_a_mismatch_failure_into_usage(tmp_path) -> None:
    """#21069: settlement saw no result; one appearing before classification must not attach usage to FAILED."""
    reads = iter([(None, ""), (_SUCCESS, "done"), (_SUCCESS, "done")])
    with patch("llc.adapters.claude_code_adapter.resolve_result_event", side_effect=lambda *_: next(reads)):
        result = await _status_reused_pid(tmp_path, [_init("none")], ClaudeCodeAdapter())
    assert (result.status, result.error) == (LLCRunStatus.FAILED, IDENTITY_MISMATCH_REASON)
    assert (result.tokens_in, result.tokens_out) == (None, None)
