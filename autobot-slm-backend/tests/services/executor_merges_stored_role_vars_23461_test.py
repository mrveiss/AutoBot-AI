# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``PlaybookExecutor.execute_playbook`` stages what ``merge_run_vars`` returns, and refuses what it refuses (#23461).

The provider tests drive ``merge_run_vars`` directly, so they would pass if the executor stopped calling it. These
run a whole ``execute_playbook`` (the harness of ``test_self_update_systemd_detach_11492.py``, loaded by path and
reused) with ``merge_run_vars`` replaced by a recorder.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

_HARNESS = Path(__file__).with_name("test_self_update_systemd_detach_11492.py")
_SPEC = importlib.util.spec_from_file_location("_executor_harness_23461", _HARNESS)
h = importlib.util.module_from_spec(_SPEC)  # type: ignore[arg-type]
_SPEC.loader.exec_module(h)  # type: ignore[union-attr]


class _Refused(RuntimeError):
    """Stands in for ``DeploySecretUnavailable`` (a MagicMock in the harness's loader)."""


def _executor(ansible_dir):
    executor = h._executor(ansible_dir)
    executor.inventory_path = ansible_dir / "slm-nodes.yml"
    return executor


def _prepare(tmp_path, monkeypatch):
    ansible_dir = h._stage_dir_fixture(tmp_path, monkeypatch)
    h._stub_staged_file_writers(tmp_path, monkeypatch)
    h._stub_ansible_invocation(monkeypatch)
    staged: list = []

    def _record(extra_vars, uid_tmp_dir=None, unsafe_keys=()):
        staged.append((dict(extra_vars), tuple(unsafe_keys)))
        path = Path(uid_tmp_dir or tmp_path) / "autobot_evars_run.json"
        path.write_text(json.dumps(extra_vars), encoding="utf-8")  # noqa: async_blocking_io
        return path

    monkeypatch.setattr(h._pe, "write_temp_extra_vars", _record)
    monkeypatch.setattr(h._pe, "DeploySecretUnavailable", _Refused)
    monkeypatch.setattr(h._pe, "refusal_result", lambda exc: {"success": False, "output": str(exc), "returncode": -1})
    return ansible_dir, staged


@pytest.mark.asyncio
async def test_the_executor_stages_what_merge_run_vars_returns(tmp_path, monkeypatch):
    ansible_dir, staged = _prepare(tmp_path, monkeypatch)
    merge = AsyncMock(return_value=({"llm_num_parallel": 8, "caller": "1"}, ("llm_num_parallel", "caller")))
    monkeypatch.setattr(h._pe, "merge_run_vars", merge)

    result = await _executor(ansible_dir).execute_playbook("update-all-nodes.yml", extra_vars={"caller": "1"})

    assert result["success"] is True
    merge.assert_awaited_once_with({}, {"caller": "1"}, ansible_dir, "update-all-nodes.yml")
    assert staged == [({"llm_num_parallel": 8, "caller": "1"}, ("llm_num_parallel", "caller"))]


@pytest.mark.asyncio
async def test_a_refused_merge_fails_the_run_before_anything_is_staged_or_spawned(tmp_path, monkeypatch):
    ansible_dir, staged = _prepare(tmp_path, monkeypatch)
    monkeypatch.setattr(h._pe, "merge_run_vars", AsyncMock(side_effect=_Refused("settings of role 'llm' unreadable")))

    result = await _executor(ansible_dir).execute_playbook("update-all-nodes.yml")

    assert result["success"] is False and "role 'llm'" in result["output"]
    assert staged == []
    h._pe.PlaybookExecutor._run_subprocess.assert_not_awaited()
