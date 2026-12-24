# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Settings writers set and save in one ``settings_write()``.

Web research, agent rollback and the selected model (#23721); inference optimization settings (#23724);
the cloud provider selection (#23728). A name that holds a dot stays one key (#23759).
"""

import asyncio
import fcntl
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from config.loader import ENV_VAR_MAPPINGS
from config.settings_merge_test import _manager, _saved, _write
from services import config_rollback, web_research_config

_AGENT = "orchestrator"


def _save_web_research(manager):
    web_research_config.save_settings(manager, {"preferred_method": "new"})


def _roll_back_agent(manager):
    config_rollback.apply_snapshot("agent", _AGENT, {"model": "new"})


def _select_model(manager):
    manager.update_llm_model("new")


_WRITERS = [
    pytest.param(_save_web_research, "web_research.preferred_method", id="web-research"),
    pytest.param(_roll_back_agent, f"agents.{_AGENT}.model", id="agent-rollback"),
    pytest.param(_select_model, "backend.llm.local.providers.ollama.selected_model", id="llm-model"),
]


def _nested(path, value):
    for key in reversed(path.split(".")):
        value = {key: value}
    return value


def _value_on_disk(tmp_path, path):
    node = _saved(tmp_path)
    for key in path.split("."):
        node = node[key]
    return node


@pytest.fixture
def live_manager(tmp_path, monkeypatch):
    """Build the live ``config_manager`` over a settings file that holds *saved*."""

    for name in ENV_VAR_MAPPINGS:  # an override would replace the saved value on every reload
        monkeypatch.delenv(name, raising=False)

    def build(saved):
        manager = _manager(tmp_path, saved)
        monkeypatch.setattr("config.config_manager", manager, raising=False)
        monkeypatch.setattr(config_rollback.ConfigService, "clear_cache", lambda: None)
        return manager

    return build


@pytest.mark.parametrize("write,path", _WRITERS)
def test_a_reload_between_the_set_and_the_save_does_not_lose_the_change(
    live_manager, tmp_path, monkeypatch, write, path
):
    manager = live_manager(_nested(path, "old"))
    set_nested = manager.set_nested
    reloads: list[threading.Thread] = []

    def set_then_let_a_reload_try(key, value):
        set_nested(key, value)
        reloads.append(threading.Thread(target=manager.reload))
        reloads[-1].start()
        reloads[-1].join(0.2)  # outside a transaction the reload finishes here and drops the value just set

    monkeypatch.setattr(manager, "set_nested", set_then_let_a_reload_try)
    write(manager)
    for reload in reloads:
        reload.join(5)
        assert not reload.is_alive()

    assert reloads, "the writer never set a value"
    assert _value_on_disk(tmp_path, path) == "new"
    assert manager.get_nested(path) == "new"


@pytest.mark.parametrize("write,path", _WRITERS)
def test_a_failed_save_leaves_no_path_pending(live_manager, tmp_path, write, path):
    manager = live_manager(_nested(path, "old"))
    with patch("config.sync_ops.save_changes", side_effect=OSError("disk full")), pytest.raises(OSError):
        write(manager)
    assert manager.get_nested_loaded(path) == "old"

    _write(tmp_path, _nested(path, "chosen by another process"))
    manager.set_nested("ui.theme", "b")
    manager.save_settings()

    assert _value_on_disk(tmp_path, path) == "chosen by another process"


def test_update_llm_model_takes_the_yaml_lock_before_the_settings_lock(live_manager, monkeypatch):
    manager = live_manager({})
    taken = []
    flock = fcntl.flock

    def recording_flock(lock_file, operation):
        if operation == fcntl.LOCK_EX:
            taken.append(Path(lock_file.name).name)
        return flock(lock_file, operation)

    monkeypatch.setattr("autobot_shared.generated_file_output.fcntl.flock", recording_flock)
    manager.update_llm_model("new")

    # Only the outermost hold of a lock reaches flock, so this order shows the YAML lock was taken first.
    assert taken == ["config.yaml.lock", "settings.json.lock"]


def _post_inference_settings(monkeypatch, manager, **settings):
    from api import llm_optimization

    monkeypatch.setattr(llm_optimization, "config", manager)
    body = llm_optimization.InferenceOptimizationSettings(**settings)
    return asyncio.run(llm_optimization.update_inference_optimization_settings(body, admin_check=True))


def test_posted_inference_settings_are_saved(live_manager, tmp_path, monkeypatch):
    """The handler called ``config.save()``, which does not exist, so every save answered 500."""
    manager = live_manager({"optimization": {"other": {"kept": 1}}})

    answer = _post_inference_settings(monkeypatch, manager, cloud_max_batch_size=37)

    assert answer["status"] == "success"
    assert _value_on_disk(tmp_path, "optimization.cloud.max_batch_size") == 37
    assert _value_on_disk(tmp_path, "optimization.other") == {"kept": 1}


def test_inference_settings_whose_save_fails_are_not_written_later(live_manager, tmp_path, monkeypatch):
    manager = live_manager(_nested("optimization.cloud.max_batch_size", 5))
    with (
        patch("config.sync_ops.save_changes", side_effect=OSError("disk full")),
        pytest.raises(HTTPException) as error,
    ):
        _post_inference_settings(monkeypatch, manager, cloud_max_batch_size=37)
    assert error.value.status_code == 500

    manager.set_nested("ui.theme", "b")
    manager.save_settings()

    assert _value_on_disk(tmp_path, "optimization.cloud.max_batch_size") == 5


@pytest.mark.parametrize("provider", ["anthropic", "my.provider"])
def test_a_cloud_provider_choice_is_saved_where_the_active_model_is_resolved(
    live_manager, tmp_path, monkeypatch, provider
):
    """Also a provider whose name holds a dot (#23759)."""
    from api import llm
    from config.model_config import resolve_active_llm

    manager = live_manager({"ui": {"theme": "a"}})
    monkeypatch.setattr(llm, "config", manager)
    llm._update_cloud_provider(provider, "some-model")

    assert _value_on_disk(tmp_path, "backend.llm.cloud.provider") == provider
    assert resolve_active_llm(manager.get_llm_config()) == (provider, "some-model")


def test_an_llm_setting_whose_name_holds_a_dot_is_saved_under_that_name(live_manager, tmp_path, monkeypatch):
    from services import config_service

    manager = live_manager({"ui": {"theme": "a"}})
    monkeypatch.setattr(config_service, "config_manager", manager)
    config_service.ConfigService.update_llm_config({"a.setting": "on"})

    assert _value_on_disk(tmp_path, "llm_config")["a.setting"] == "on"


@pytest.mark.parametrize("environment", ["staging", "eu.staging"])
def test_the_timeouts_of_an_environment_whose_name_holds_a_dot_are_found(live_manager, environment):
    override = {"timeouts": {"redis": {"operations": {"get": 7}}}}
    manager = live_manager(
        {"timeouts": {"redis": {"operations": {"get": 3, "set": 4}}}, "environments": {environment: override}}
    )

    assert manager.get_timeout_for_env("redis.operations", "get", environment=environment) == 7.0
    assert manager.get_timeout_for_env("redis.operations", "set", environment=environment) == 4.0
    assert manager.get_timeout_group("redis.operations", environment=environment) == {"get": 7.0, "set": 4.0}
