# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``execute_playbook`` returns a named-key failure for a refused vault read and creates no inventory (#22630).

Drives the REAL ``execute_playbook`` with only its I/O collaborators replaced.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

_SLM_ROOT = Path(__file__).resolve().parent.parent
if str(_SLM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SLM_ROOT))


def _load_real_playbook_executor(mp):
    spec = importlib.util.spec_from_file_location(
        "playbook_executor_under_secret_refusal_test", _SLM_ROOT / "services" / "playbook_executor.py"
    )
    module = importlib.util.module_from_spec(spec)
    mp.setitem(sys.modules, "playbook_executor_under_secret_refusal_test", module)
    spec.loader.exec_module(module)
    return module


playbook_executor = None  # the real module, loaded once per file by the fixture below


@pytest.fixture(scope="module", autouse=True)
def _real_playbook_executor():
    """Load the real module with its ``sys.modules`` entry undone when the file's tests end."""
    global playbook_executor
    with pytest.MonkeyPatch.context() as mp:
        playbook_executor = _load_real_playbook_executor(mp)
        yield


_FAILURE = {"success": False, "output": "Error: refused 'hf_token'", "returncode": -1, "timed_out": False}


class _Refused(RuntimeError):
    """Stands for ``DeploySecretUnavailable``, so the file does not depend on what ``ansible_secrets`` loaded as."""


def _executor(tmp_path: Path, monkeypatch, resolved):
    (tmp_path / "p.yml").write_text("- hosts: all\n", encoding="utf-8")
    executor = playbook_executor.PlaybookExecutor(ansible_dir=tmp_path)
    monkeypatch.setattr(executor, "_refresh_ansible_dir", lambda: None)
    monkeypatch.setattr(executor, "_update_code_source", AsyncMock(return_value=None))
    monkeypatch.setattr(executor, "_code_source_sync_failure_result", lambda *_a: None)
    monkeypatch.setattr(executor, "_select_inventory", AsyncMock(return_value=(tmp_path / "inventory", None)))
    monkeypatch.setattr(executor, "_stage_extra_vars", lambda *_a: None)
    monkeypatch.setattr(playbook_executor, "DeploySecretUnavailable", _Refused)
    monkeypatch.setattr(playbook_executor, "refusal_result", lambda _exc: _FAILURE)
    monkeypatch.setattr(playbook_executor, "resolve_deploy_secrets", AsyncMock(**resolved))
    monkeypatch.setattr(executor, "_run_subprocess", AsyncMock(return_value={"output": "", "returncode": 0}))
    return executor


def test_a_consumer_refusal_returns_the_failure_result_and_creates_no_inventory(tmp_path, monkeypatch):
    executor = _executor(tmp_path, monkeypatch, {"side_effect": _Refused("hf_token")})
    result = asyncio.run(executor.execute_playbook(playbook_name="p.yml"))
    assert result == _FAILURE
    executor._select_inventory.assert_not_called()
    executor._run_subprocess.assert_not_called()


def test_a_non_consumer_runs_with_no_secret_extra_vars(tmp_path, monkeypatch):
    executor = _executor(tmp_path, monkeypatch, {"return_value": {}})
    result = asyncio.run(executor.execute_playbook(playbook_name="p.yml"))
    assert result["success"] is True
    executor._select_inventory.assert_awaited_once()
