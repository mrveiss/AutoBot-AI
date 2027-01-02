# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for rate-limit detection + backoff recovery for registry adapters (GH#9773).

Covers:
  1. is_rate_limit_output detects known rate-limit markers.
  2. is_rate_limit_output is conservative — plain failures are NOT classified.
  3. ClaudeCodeAdapter._status returns RATE_LIMITED when output contains markers.
  4. ClaudeCodeAdapter._status returns COMPLETED when output is clean.
  5. _dispatch_registry_adapter raises ProviderRateLimited on RATE_LIMITED status.
  6. _dispatch_registry_adapter raises AdapterRunFailed on plain FAILED status.
  7. _run_adapter applies backoff when ProviderRateLimited is raised by a registry
     adapter (end-to-end: RATE_LIMITED status -> ProviderRateLimited -> backoff).
"""

import json
import os
import tempfile
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from llc.adapters.base import AdapterRunStatus
from llc.adapters.subprocess_support import is_rate_limit_output
from llc.exceptions import AdapterRunFailed, ProviderRateLimited
from llc.models.enums import LLCRunStatus
from llc.scheduler.adapter_dispatch import _dispatch_registry_adapter
from llc.scheduler.heartbeat_scheduler import LLCHeartbeatScheduler

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_COMPANY_UUID = uuid.UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")
_AGENT_ID = "agent-rl-registry-test"
_RUN_ID = uuid.UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")


def _make_agent(**kwargs):
    defaults = {
        "agent_id": _AGENT_ID,
        "company_id": _COMPANY_UUID,
        "name": "Registry RL Test Agent",
        "heartbeat_cron": "*/5 * * * *",
        "heartbeat_enabled": True,
        "adapter_type": "claude_code",
        "adapter_config": {"output_dir": "/tmp"},
        "context_mode": "thin",
        # #16950: a real agent row always carries org_role (non-null, default "worker"),
        # and dispatch refuses a run without one.
        "org_role": "worker",
    }
    defaults.update(kwargs)
    return defaults


def _make_adapter_returning(status: LLCRunStatus) -> MagicMock:
    """Return a mock LLCAdapter whose status() immediately returns *status* (terminal)."""
    adapter = MagicMock()
    adapter.invoke = AsyncMock(return_value="fake-run-id")
    adapter.status = AsyncMock(
        return_value=AdapterRunStatus(status=status, error="test" if status == LLCRunStatus.FAILED else None)
    )
    adapter.cancel = AsyncMock()
    return adapter


def _make_redis():
    redis = AsyncMock()
    redis.zadd = AsyncMock(return_value=1)
    redis.zscore = AsyncMock(return_value=None)
    return redis


# ---------------------------------------------------------------------------
# 1–2. is_rate_limit_output detection
# ---------------------------------------------------------------------------


class TestIsRateLimitOutput:
    def test_detects_rate_limit_error(self):
        assert is_rate_limit_output("Error: rate_limit_error — too many tokens")

    def test_detects_429(self):
        assert is_rate_limit_output('{"type": "error", "error": {"status": 429}}')

    def test_detects_overloaded(self):
        assert is_rate_limit_output("API is overloaded, please retry later")

    def test_detects_quota(self):
        assert is_rate_limit_output("Monthly quota exceeded for this account")

    def test_detects_too_many_requests(self):
        assert is_rate_limit_output("Too many requests — slow down")

    def test_detects_529(self):
        assert is_rate_limit_output("HTTP 529 returned by API")

    def test_does_not_classify_clean_success(self):
        assert not is_rate_limit_output('{"type": "result", "result": "Task completed successfully."}')

    def test_does_not_classify_generic_error(self):
        assert not is_rate_limit_output("subprocess exited with code 1: unknown error")

    def test_none_input_returns_false(self):
        assert not is_rate_limit_output(None)

    def test_empty_string_returns_false(self):
        assert not is_rate_limit_output("")

    def test_case_insensitive(self):
        assert is_rate_limit_output("RATE LIMIT EXCEEDED")
        assert is_rate_limit_output("Rate_Limit_Error")


# ---------------------------------------------------------------------------
# 3–4. ClaudeCodeAdapter._status rate-limit detection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestClaudeCodeAdapterStatusRateLimit:
    async def test_returns_rate_limited_when_output_has_markers(self):
        import time as _time

        from llc.adapters.claude_code_adapter import ClaudeCodeAdapter, _state_path

        adapter = ClaudeCodeAdapter()

        with tempfile.TemporaryDirectory() as td:
            run_id = "1234/session-rl"
            output_file = os.path.join(td, f"llc_agent_agent-1_{run_id.replace('/', '_')}.jsonl")

            # Write rate-limit content to output file
            with open(output_file, "w", encoding="utf-8") as fh:
                fh.write('{"type": "error", "error": {"message": "rate_limit_error"}}\n')

            # Write state file referencing output_file; started_at is recent so
            # the base _status() does not trigger the timeout path before probe_pid.
            state = {
                "pid": 1234,
                "session_id": "session-rl",
                "agent_id": "agent-1",
                "output_file": output_file,
                "started_at": _time.time(),
                "timeout_seconds": 3600,
            }
            with open(_state_path(td, run_id), "w", encoding="utf-8") as fh:
                json.dump(state, fh)

            cfg = {"agent_id": "agent-1", "adapter_config": {"output_dir": td}}

            with patch("os.kill", side_effect=ProcessLookupError()):
                result = await adapter._status(cfg, run_id)

        assert result.status == LLCRunStatus.RATE_LIMITED
        assert result.error is not None
        assert "rate-limited" in result.error

    async def test_returns_completed_when_output_is_clean(self):
        import time as _time

        from llc.adapters.claude_code_adapter import ClaudeCodeAdapter, _state_path

        adapter = ClaudeCodeAdapter()

        with tempfile.TemporaryDirectory() as td:
            run_id = "5678/session-ok"
            output_file = os.path.join(td, f"llc_agent_agent-2_{run_id.replace('/', '_')}.jsonl")

            with open(output_file, "w", encoding="utf-8") as fh:
                fh.write('{"type": "result", "subtype": "success"}\n')

            state = {
                "pid": 5678,
                "session_id": "session-ok",
                "agent_id": "agent-2",
                "output_file": output_file,
                "started_at": _time.time(),
                "timeout_seconds": 3600,
            }
            with open(_state_path(td, run_id), "w", encoding="utf-8") as fh:
                json.dump(state, fh)

            cfg = {"agent_id": "agent-2", "adapter_config": {"output_dir": td}}

            with patch("os.kill", side_effect=ProcessLookupError()):
                result = await adapter._status(cfg, run_id)

        assert result.status == LLCRunStatus.COMPLETED

    async def test_running_pid_not_reclassified(self):
        from llc.adapters.claude_code_adapter import ClaudeCodeAdapter

        adapter = ClaudeCodeAdapter()
        cfg = {"agent_id": "agent-3", "adapter_config": {}}

        with patch("os.kill", return_value=None):  # PID alive
            result = await adapter._status(cfg, "9999/session-run")

        assert result.status == LLCRunStatus.RUNNING

    async def test_success_result_event_with_rate_limit_in_summary_returns_completed(self):
        """M1(a): success result event + 'rate limit' in summary → COMPLETED, not RATE_LIMITED.

        Validates C1's gate: a clean success event prevents false-positive
        reclassification even when rate-limit keywords appear in the transcript
        (e.g. in a tool output summary or agent log line).
        """
        import time as _time

        from llc.adapters.claude_code_adapter import ClaudeCodeAdapter, _state_path

        adapter = ClaudeCodeAdapter()

        with tempfile.TemporaryDirectory() as td:
            run_id = "2001/session-fp-rl"
            output_file = os.path.join(td, f"llc_agent_agent-fp_{run_id.replace('/', '_')}.jsonl")

            with open(output_file, "w", encoding="utf-8") as fh:
                # Transcript mentions "rate limit" incidentally in a tool summary line,
                # but the run completed successfully.
                fh.write('{"type": "assistant", "message": "Checked API — no rate limit hit today."}\n')
                fh.write('{"type": "result", "subtype": "success", "is_error": false}\n')

            state = {
                "pid": 2001,
                "session_id": "session-fp-rl",
                "agent_id": "agent-fp",
                "output_file": output_file,
                "started_at": _time.time(),
                "timeout_seconds": 3600,
            }
            with open(_state_path(td, run_id), "w", encoding="utf-8") as fh:
                json.dump(state, fh)

            cfg = {"agent_id": "agent-fp", "adapter_config": {"output_dir": td}}

            with patch("os.kill", side_effect=ProcessLookupError()):
                result = await adapter._status(cfg, run_id)

        assert result.status == LLCRunStatus.COMPLETED, (
            "A success result event must gate out keyword scanning; "
            "'rate limit' in a tool summary must not trigger RATE_LIMITED."
        )

    async def test_success_result_event_with_issue_number_429_returns_completed(self):
        """M1(b): success result event + 'issue #9429' in content → COMPLETED, not RATE_LIMITED.

        Validates C1's gate prevents '429' substring matches on issue numbers,
        commit SHAs, or tool IDs in otherwise successful transcripts.
        """
        import time as _time

        from llc.adapters.claude_code_adapter import ClaudeCodeAdapter, _state_path

        adapter = ClaudeCodeAdapter()

        with tempfile.TemporaryDirectory() as td:
            run_id = "2002/session-fp-429"
            output_file = os.path.join(td, f"llc_agent_agent-fp2_{run_id.replace('/', '_')}.jsonl")

            with open(output_file, "w", encoding="utf-8") as fh:
                # '429' appears as an issue number in the transcript, not an HTTP status.
                fh.write('{"type": "assistant", "message": "Fixed issue #9429 and closed PR."}\n')
                fh.write('{"type": "result", "subtype": "success", "is_error": false}\n')

            state = {
                "pid": 2002,
                "session_id": "session-fp-429",
                "agent_id": "agent-fp2",
                "output_file": output_file,
                "started_at": _time.time(),
                "timeout_seconds": 3600,
            }
            with open(_state_path(td, run_id), "w", encoding="utf-8") as fh:
                json.dump(state, fh)

            cfg = {"agent_id": "agent-fp2", "adapter_config": {"output_dir": td}}

            with patch("os.kill", side_effect=ProcessLookupError()):
                result = await adapter._status(cfg, run_id)

        assert (
            result.status == LLCRunStatus.COMPLETED
        ), "Issue number '429' in a successful transcript must not trigger RATE_LIMITED."

    async def test_no_result_event_with_rate_limit_tail_returns_rate_limited(self):
        """M1(c): NO result event + rate_limit_error in tail → RATE_LIMITED.

        Validates C1's gate: when the process is killed mid-stream (no result
        event written), the real rate-limit-kill signature is correctly detected.
        """
        import time as _time

        from llc.adapters.claude_code_adapter import ClaudeCodeAdapter, _state_path

        adapter = ClaudeCodeAdapter()

        with tempfile.TemporaryDirectory() as td:
            run_id = "2003/session-midkill"
            output_file = os.path.join(td, f"llc_agent_agent-mk_{run_id.replace('/', '_')}.jsonl")

            with open(output_file, "w", encoding="utf-8") as fh:
                # No result event — process was killed mid-stream by provider.
                fh.write('{"type": "system", "subtype": "init"}\n')
                fh.write('{"type": "error", "error": {"type": "rate_limit_error", "message": "Too many tokens"}}\n')

            state = {
                "pid": 2003,
                "session_id": "session-midkill",
                "agent_id": "agent-mk",
                "output_file": output_file,
                "started_at": _time.time(),
                "timeout_seconds": 3600,
            }
            with open(_state_path(td, run_id), "w", encoding="utf-8") as fh:
                json.dump(state, fh)

            cfg = {"agent_id": "agent-mk", "adapter_config": {"output_dir": td}}

            with patch("os.kill", side_effect=ProcessLookupError()):
                result = await adapter._status(cfg, run_id)

        assert (
            result.status == LLCRunStatus.RATE_LIMITED
        ), "Mid-stream kill with rate_limit_error and no result event must be RATE_LIMITED."


# ---------------------------------------------------------------------------
# 5–6. _dispatch_registry_adapter: RATE_LIMITED → ProviderRateLimited
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestDispatchRegistryAdapterRateLimitTranslation:
    async def test_rate_limited_status_raises_provider_rate_limited(self):
        """RATE_LIMITED terminal status must raise ProviderRateLimited (not AdapterRunFailed)."""
        agent = _make_agent()
        adapter = _make_adapter_returning(LLCRunStatus.RATE_LIMITED)

        with (
            patch("llc.scheduler.adapter_dispatch._issue_run_key", AsyncMock(return_value=(None, None))),
            patch("llc.scheduler.adapter_dispatch._revoke_run_key", AsyncMock()),
        ):
            with pytest.raises(ProviderRateLimited):
                await _dispatch_registry_adapter(adapter, agent, {})

    async def test_failed_status_raises_adapter_run_failed(self):
        """Plain FAILED terminal status must raise AdapterRunFailed (regression guard)."""
        agent = _make_agent()
        adapter = _make_adapter_returning(LLCRunStatus.FAILED)

        with (
            patch("llc.scheduler.adapter_dispatch._issue_run_key", AsyncMock(return_value=(None, None))),
            patch("llc.scheduler.adapter_dispatch._revoke_run_key", AsyncMock()),
        ):
            with pytest.raises(AdapterRunFailed):
                await _dispatch_registry_adapter(adapter, agent, {})

    async def test_completed_status_does_not_raise(self):
        """COMPLETED terminal status must return without raising."""
        agent = _make_agent()
        adapter = _make_adapter_returning(LLCRunStatus.COMPLETED)

        with (
            patch("llc.scheduler.adapter_dispatch._issue_run_key", AsyncMock(return_value=(None, None))),
            patch("llc.scheduler.adapter_dispatch._revoke_run_key", AsyncMock()),
        ):
            await _dispatch_registry_adapter(adapter, agent, {})  # must not raise

    async def test_failed_run_still_charges_the_tokens_it_spent(self):
        """A turn-limit run spent real tokens: the budget sees them before the run fails (#20202)."""
        agent = _make_agent()
        adapter = _make_adapter_returning(LLCRunStatus.FAILED)
        spent = AdapterRunStatus(status=LLCRunStatus.FAILED, error="turn limit", tokens_in=120, tokens_out=30)
        adapter.status = AsyncMock(return_value=spent)
        ingest = AsyncMock()

        with (
            patch("llc.scheduler.adapter_dispatch._issue_run_key", AsyncMock(return_value=(None, None))),
            patch("llc.scheduler.adapter_dispatch._revoke_run_key", AsyncMock()),
            patch("llc.scheduler.adapter_dispatch._ingest_adapter_usage", ingest),
        ):
            with pytest.raises(AdapterRunFailed):
                await _dispatch_registry_adapter(adapter, agent, {})

        ingest.assert_awaited_once_with(agent, spent, "fake-run-id")  # the run id dedupes a retry (#21332)


# ---------------------------------------------------------------------------
# 7. End-to-end: RATE_LIMITED status -> ProviderRateLimited -> backoff
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_adapter_applies_backoff_for_registry_rate_limit():
    """_run_adapter must apply the GH#8204 backoff path when a registry adapter
    signals RATE_LIMITED (i.e. when _dispatch_registry_adapter raises ProviderRateLimited).
    """
    scheduler = LLCHeartbeatScheduler()
    agent = _make_agent()
    redis = _make_redis()

    session_mock = AsyncMock()
    # Execute calls, in order (#19582): SELECT retry_count + agent_id, the per-agent row
    # lock, then the UPDATE that claims RUNNING -- reported as one row claimed, so the
    # run is not superseded -- and the UPDATE of its wakeup request (#24484).
    retry_count_result = MagicMock()
    retry_count_result.first.return_value = MagicMock(retry_count=0, agent_id=_AGENT_ID)
    session_mock.execute = AsyncMock(side_effect=[retry_count_result, MagicMock(), MagicMock(rowcount=1), MagicMock()])
    session_mock.commit = AsyncMock()
    ctx_mgr_running = MagicMock()
    ctx_mgr_running.__aenter__ = AsyncMock(return_value=session_mock)
    ctx_mgr_running.__aexit__ = AsyncMock(return_value=False)

    # Second session: _handle_rate_limited writes RATE_LIMITED status.
    rl_session_mock = AsyncMock()
    rl_session_mock.execute = AsyncMock()
    rl_session_mock.commit = AsyncMock()
    ctx_mgr_rl = MagicMock()
    ctx_mgr_rl.__aenter__ = AsyncMock(return_value=rl_session_mock)
    ctx_mgr_rl.__aexit__ = AsyncMock(return_value=False)

    # THIRD session: the rate-limited exit hands the workspace back (#16818). It opens
    # its own session because the run's status is already written and committed by then.
    #
    # It needs a distinct mock for two reasons, and the second is why reusing the second
    # session failed rather than merely blurring: `execute.call_args` returns the LAST
    # call, so the lease query overwrote the RATE_LIMITED assertion's subject. And the
    # result must be a MagicMock -- an AsyncMock's auto-created `.scalars` is itself
    # async, so `result.scalars()` hands back a coroutine and `.all()` raises
    # AttributeError. The first session already uses a MagicMock result for that reason.
    release_result = MagicMock()
    release_result.scalars.return_value.all.return_value = []
    release_session_mock = AsyncMock()
    release_session_mock.execute = AsyncMock(return_value=release_result)
    release_session_mock.commit = AsyncMock()
    ctx_mgr_release = MagicMock()
    ctx_mgr_release.__aenter__ = AsyncMock(return_value=release_session_mock)
    ctx_mgr_release.__aexit__ = AsyncMock(return_value=False)

    call_count = 0

    def _session_factory():
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return ctx_mgr_running
        return ctx_mgr_rl if call_count == 2 else ctx_mgr_release

    with (
        patch(
            "llc.scheduler.heartbeat_scheduler.get_async_session_factory",
            return_value=_session_factory,
        ),
        patch(
            "llc.scheduler.heartbeat_scheduler.get_async_redis_client",
            AsyncMock(return_value=redis),
        ),
        patch(
            "llc.scheduler.heartbeat_scheduler._dispatch_adapter",
            AsyncMock(side_effect=ProviderRateLimited(provider="anthropic")),
        ),
    ):
        await scheduler._run_adapter(agent, _RUN_ID, {})

    # RATE_LIMITED status must have been written (not FAILED).
    rl_compiled = str(rl_session_mock.execute.call_args[0][0].compile(compile_kwargs={"literal_binds": True}))
    assert LLCRunStatus.RATE_LIMITED.value in rl_compiled
    # And the workspace must have been handed back on this exit (#16818, #17725 review):
    # a rate-limited retry is re-dispatched as a NEW run that acquires its own lease, so
    # holding this one keeps the directory unusable until its deadline.
    release_session_mock.execute.assert_awaited()
    release_compiled = str(release_session_mock.execute.call_args[0][0].compile(compile_kwargs={"literal_binds": True}))
    assert (
        "llc_workspace_leases" in release_compiled
    ), f"the rate-limited exit did not touch the lease table: {release_compiled[:120]}"
    # Agent must have been re-queued in Redis.
    redis.zadd.assert_called_once()
