# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A pid whose identity differs from the run's stamp is logged, not silently a success (GH#20466)."""

import json
import logging
import signal
import tempfile
import time
from unittest.mock import AsyncMock, patch

import psutil

from llc.adapters.process_adapter import LLCProcessAdapter
from llc.adapters.subprocess_base import SubprocessLifecycleAdapter
from llc.adapters.subprocess_support import probe_pid_identity, terminate_pid
from llc.models.enums import LLCRunStatus

from .conftest import scoped_os_kill

_SRC = "llc.adapters.subprocess_support"


def test_identity_mismatch_logs_warning_with_pid_expected_and_actual(caplog) -> None:
    with patch(f"{_SRC}._start_stamp", return_value=222.5), caplog.at_level(logging.WARNING, logger=_SRC):
        status = probe_pid_identity(4242, 111.5)
    assert status.status is LLCRunStatus.FAILED
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(msgs) == 1
    assert "4242" in msgs[0] and "111.5" in msgs[0] and "222.5" in msgs[0]


def test_matching_identity_logs_nothing(caplog) -> None:
    with patch(f"{_SRC}._start_stamp", return_value=111.5), caplog.at_level(logging.DEBUG, logger=_SRC):
        assert probe_pid_identity(4242, 111.5).status is LLCRunStatus.RUNNING
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_vanished_pid_is_a_normal_exit_without_warning(caplog) -> None:
    with (
        patch(f"{_SRC}._start_stamp", side_effect=psutil.NoSuchProcess(4242)),
        caplog.at_level(logging.WARNING, logger=_SRC),
    ):
        assert probe_pid_identity(4242, 111.5).status is LLCRunStatus.COMPLETED
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# --- #22555: a mismatch is never signalled and names the run; a verified failure is stopped ---

_BASE = "llc.adapters.subprocess_base"


class _Adapter(SubprocessLifecycleAdapter):
    _LOG_NAME = "TestAdapter22555"

    @staticmethod
    def _state_path(output_dir: str, run_id: str) -> str:
        return f"{output_dir}/{run_id.replace('/', '_')}.json"


def _write_state(td: str, run_id: str, **extra) -> None:
    state = {"pid": 4242, "create_time": 111.5, "started_at": time.time(), "timeout_seconds": 10**9, **extra}
    with open(_Adapter._state_path(td, run_id), "w", encoding="utf-8") as fh:
        json.dump(state, fh)


async def test_base_status_mismatch_logs_pid_and_run_id_and_never_signals(caplog) -> None:
    with tempfile.TemporaryDirectory() as td:
        _write_state(td, "4242")
        cfg = {"adapter_config": {"output_dir": td}}
        with (
            patch(f"{_SRC}._start_stamp", return_value=222.5),
            scoped_os_kill(4242) as kill,
            patch(f"{_SRC}.os.killpg") as killpg,
            caplog.at_level(logging.WARNING),
        ):
            status = await _Adapter().status(cfg, "4242")
    assert status.status is LLCRunStatus.FAILED
    kill.assert_not_called()
    killpg.assert_not_called()
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1  # one warning per poll, not one from the probe plus one from the adapter
    assert "4242" in warnings[0] and "run_id 4242" in warnings[0] and "222.5" in warnings[0]


async def test_process_adapter_status_mismatch_logs_pid_and_run_id(caplog) -> None:
    with patch(f"{_SRC}._start_stamp", return_value=222.5), caplog.at_level(logging.WARNING):
        status = await LLCProcessAdapter().status({}, "4242:111.5")
    assert status.status is LLCRunStatus.FAILED
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "run_id 4242:111.5" in warnings[0] and "PID 4242" in warnings[0]


async def test_terminate_pid_never_signals_a_mismatched_identity() -> None:
    with (
        patch(f"{_SRC}._start_stamp", return_value=222.5),
        scoped_os_kill(4242) as kill,
        patch(f"{_SRC}.os.killpg") as killpg,
    ):
        assert await terminate_pid(4242, 1, "t", 111.5) is True
    kill.assert_not_called()
    killpg.assert_not_called()


async def test_verified_stalled_failed_run_is_terminated() -> None:
    adapter = _Adapter()
    with tempfile.TemporaryDirectory() as td:
        _write_state(td, "4242", output_file=f"{td}/out", first_output_deadline=0.0, stall_deadline=0.0)
        cfg = {"adapter_config": {"output_dir": td}}
        with (
            patch(f"{_SRC}._start_stamp", return_value=111.5),
            patch(f"{_BASE}._stall_reason", return_value="stalled"),
            patch.object(adapter, "cancel", new=AsyncMock()) as cancel,
        ):
            status = await adapter.status(cfg, "4242")
    assert status.status is LLCRunStatus.FAILED
    cancel.assert_awaited_once()


async def test_terminate_pid_sends_sigterm_to_a_verified_identity() -> None:
    """A matching stamp is the only thing that lets terminate_pid signal: SIGTERM goes to the group."""
    with (
        patch(f"{_SRC}._start_stamp", return_value=111.5),
        patch(f"{_SRC}.os.getpgid", return_value=4242),
        patch(f"{_SRC}.os.killpg") as killpg,
        scoped_os_kill(4242, side_effect=ProcessLookupError),
    ):
        assert await terminate_pid(4242, 1, "t", 111.5) is False  # signalled, then seen gone
    killpg.assert_called_once_with(4242, signal.SIGTERM)
