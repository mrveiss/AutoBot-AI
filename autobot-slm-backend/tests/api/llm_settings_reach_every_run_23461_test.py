# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Saved LLM settings reach every later ``llm`` role run, not only the LLM page's Apply (#23461).

``api/llm_config.py`` is loaded by path through the stubs of ``test_llm_config_round_trip_17826.py`` (reused,
not copied), with the real ``services/role_settings.py``. The merge the executor runs for every playbook,
``role_settings.merge_run_vars``, is driven directly with the session it reads settings in.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

_ROUND_TRIP = Path(__file__).with_name("test_llm_config_round_trip_17826.py")
_SPEC = importlib.util.spec_from_file_location("_round_trip_stubs_23461", _ROUND_TRIP)
rt = importlib.util.module_from_spec(_SPEC)  # type: ignore[arg-type]
_SPEC.loader.exec_module(rt)  # type: ignore[union-attr]


@pytest.fixture()
def llm(monkeypatch):
    """``(api.llm_config, services.role_settings)`` as loaded together under the stubs."""
    vault = SimpleNamespace(configured=True, create=AsyncMock(), rotate=AsyncMock(), read=AsyncMock())
    rt._install_stubs(monkeypatch, vault)
    rt._install_slm_vault(monkeypatch)
    rt._install_pending_store(monkeypatch)
    module = rt._load(monkeypatch, "_llm_config_under_test_23461", "api/llm_config.py")
    return module, sys.modules["services.role_settings"]


def _open_session_of(monkeypatch, role_settings, db) -> None:
    @asynccontextmanager
    async def _session():
        yield db

    monkeypatch.setattr(role_settings.database, "db_service", SimpleNamespace(session=_session), raising=False)


_SAVED = {
    "llm_ollama_host": "ollama.example.test",
    "llm_ollama_port": "11500",
    "llm_gpu_models": json.dumps(["gpu-a", "gpu-b"]),
    "llm_cpu_models": json.dumps(["cpu-a"]),
    "llm_max_loaded_models": "3",
    "llm_num_parallel": "8",
    "llm_keep_alive": "30m",
    "llm_flash_attention": "false",
    "llm_kv_cache_type": "f16",
}


@pytest.mark.asyncio
async def test_a_later_llm_run_renders_the_saved_settings(llm, monkeypatch, tmp_path):
    llm_config, role_settings = llm
    _open_session_of(monkeypatch, role_settings, rt._Db(dict(_SAVED)))

    merged, unsafe = await role_settings.merge_run_vars({}, {"role_name": "llm"}, tmp_path, "update-llm-config.yml")

    assert merged == {
        "llm_host": "ollama.example.test",
        "llm_port": 11500,
        "llm_gpu_models": ["gpu-a", "gpu-b"],
        "llm_cpu_models": ["cpu-a"],
        "llm_gpu_models_csv": "gpu-a,gpu-b",
        "llm_cpu_models_csv": "cpu-a",
        "llm_max_loaded_models": 3,
        "llm_num_parallel": 8,
        "llm_keep_alive": "30m",
        "llm_flash_attention": False,
        "llm_kv_cache_type": "f16",
        "role_name": "llm",
    }
    assert "llm_pull_models" not in merged, "pulling models stays Apply-only"
    assert "llm_host" in unsafe


@pytest.mark.asyncio
async def test_contrast_without_the_provider_the_run_carries_nothing_and_renders_the_role_defaults(
    llm, monkeypatch, tmp_path
):
    """The #23461 defect: this is the merge as it was, and it holds no stored value."""
    llm_config, role_settings = llm
    _open_session_of(monkeypatch, role_settings, rt._Db(dict(_SAVED)))
    role_settings.unregister_role_vars_provider("llm")

    merged, _ = await role_settings.merge_run_vars({}, {"role_name": "llm"}, tmp_path, "update-llm-config.yml")

    assert merged == {"role_name": "llm"} and "llm_num_parallel" not in merged


@pytest.mark.asyncio
async def test_nothing_saved_yet_means_the_role_defaults_apply(llm, monkeypatch, tmp_path):
    llm_config, role_settings = llm
    _open_session_of(monkeypatch, role_settings, rt._Db({}))
    assert (await role_settings.merge_run_vars({}, None, tmp_path, "update-llm-config.yml"))[0] == {}


@pytest.mark.asyncio
async def test_a_partial_save_pins_only_what_was_saved(llm, monkeypatch, tmp_path):
    """A providers-only save stores no host or parallelism: the role's own defaults must still apply to them."""
    llm_config, role_settings = llm
    providers_only = {"llm_providers": json.dumps([{"name": "openai", "enabled": True}])}
    _open_session_of(monkeypatch, role_settings, rt._Db(providers_only))

    merged, _ = await role_settings.merge_run_vars({}, None, tmp_path, "update-llm-config.yml")
    assert merged == {}, "no llm_host / llm_num_parallel / ... may be pinned from app defaults"

    _open_session_of(monkeypatch, role_settings, rt._Db({**providers_only, "llm_num_parallel": "8"}))
    merged, _ = await role_settings.merge_run_vars({}, None, tmp_path, "update-llm-config.yml")
    assert merged == {"llm_num_parallel": 8}, "exactly the stored row's var"


@pytest.mark.asyncio
async def test_an_empty_saved_model_list_means_the_role_defaults(llm, monkeypatch, tmp_path):
    llm_config, role_settings = llm
    _open_session_of(monkeypatch, role_settings, rt._Db({"llm_gpu_models": "[]", "llm_cpu_models": "[]"}))
    assert (await role_settings.merge_run_vars({}, None, tmp_path, "update-llm-config.yml"))[0] == {}


def test_the_provider_declares_every_var_it_can_emit(llm):
    llm_config, role_settings = llm
    declared = set(role_settings._PROVIDERS["llm"].var_names)
    every = set(llm_config._every_run_role_vars(llm_config.SlmLLMConfig()))
    assert declared == every, "the names a playbook scan looks for are exactly the vars a run can receive"


def test_apply_builds_the_extra_vars_it_always_built(llm, monkeypatch):
    llm_config, role_settings = llm
    executor = SimpleNamespace(execute_playbook=AsyncMock(return_value={"success": True, "output": "o"}))
    stub = sys.modules["services.playbook_executor"]
    monkeypatch.setattr(stub, "get_playbook_executor", lambda: executor, raising=False)
    resolve = AsyncMock(return_value=(None, 2))
    monkeypatch.setattr(role_settings, "_resolve_limit", resolve)
    db = rt._Db(dict(_SAVED))
    app = FastAPI()
    app.include_router(llm_config.router)

    async def _db():
        yield db

    app.dependency_overrides[rt._no_db] = _db
    response = TestClient(app).post("/settings/admin/llm/apply", json={})

    assert response.status_code == 200, response.text
    assert response.json() == {"success": True, "message": "Apply complete", "node_count": 2, "output": "o"}
    # The LLM Apply gates on no role: every selected node counts (#23316 added the gate for TTS only).
    resolve.assert_awaited_once_with(db, None, None)
    # The dict /apply built before #23461, key for key and type for type.
    executor.execute_playbook.assert_awaited_once_with(
        playbook_name="playbooks/update-llm-config.yml",
        limit=None,
        tags=["llm"],
        extra_vars={
            "llm_host": "ollama.example.test",
            "llm_port": 11500,
            "llm_gpu_models_csv": "gpu-a,gpu-b",
            "llm_cpu_models_csv": "cpu-a",
            "llm_max_loaded_models": 3,
            "llm_num_parallel": 8,
            "llm_keep_alive": "30m",
            "llm_flash_attention": False,
            "llm_kv_cache_type": "f16",
            "llm_pull_models": True,
        },
    )
