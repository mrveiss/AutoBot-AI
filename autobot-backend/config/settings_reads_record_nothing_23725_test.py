# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What is not a settings change is never written by a later save.

An LLM config read and a generated JWT secret (#23725); a runtime provider switch and a dotted top-level key (#23728).
"""

import asyncio
from types import SimpleNamespace

import pytest

from config.loader import ENV_VAR_MAPPINGS
from config.settings_merge_test import _manager, _saved
from testkit.real_llm_service import load_real_llm_service
from tests.conftest import load_real_auth_middleware


@pytest.fixture(autouse=True)
def no_env_overrides(monkeypatch):
    for name in ENV_VAR_MAPPINGS:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    "llm",
    [
        pytest.param({}, id="no-llm-section"),
        pytest.param({"local": {"providers": {"ollama": {"selected_model": ""}}}}, id="no-model-selected"),
    ],
)
def test_reading_the_llm_config_records_no_change(tmp_path, llm):
    manager = _manager(tmp_path, {"ui": {"theme": "a"}})
    manager._config["backend"] = {"llm": llm}  # over whatever the built-in defaults supply
    manager._remember_loaded_state()

    provider = manager.get_llm_config()["unified"]["local"]["providers"]["ollama"]
    assert provider["selected_model"], "the read fills in a model"
    manager.set_nested("ui.theme", "b")
    manager.save_settings()

    assert _saved(tmp_path) == {"ui": {"theme": "b"}}


def test_a_generated_jwt_secret_is_not_written_by_a_later_save(tmp_path, monkeypatch):
    auth = load_real_auth_middleware()
    manager = _manager(tmp_path, {"ui": {"theme": "a"}})
    monkeypatch.setattr(auth, "config", manager)
    monkeypatch.setattr(auth, "ssot_config", SimpleNamespace(jwt_secret="", secret_key=""))
    warnings = []
    monkeypatch.setattr(auth.logger, "warning", lambda message, *args: warnings.append(message))

    secret = auth.AuthenticationMiddleware._get_jwt_secret(SimpleNamespace(security_config={}))
    manager.set_nested("ui.theme", "b")
    manager.save_settings()

    assert len(secret) >= 64
    assert _saved(tmp_path) == {"ui": {"theme": "b"}}
    assert secret not in str(manager.to_dict())
    assert len(warnings) == 1 and "not stored" in warnings[0] and secret not in warnings[0]


def test_a_runtime_provider_switch_is_not_written_by_a_later_save(tmp_path, monkeypatch):
    manager = _manager(tmp_path, {"ui": {"theme": "a"}})
    registry = SimpleNamespace(list_providers=lambda: [{"name": "ollama"}, {"name": "openai"}])
    service = load_real_llm_service().LLMService(registry=registry)
    monkeypatch.setattr("config.manager.get_config_manager", lambda: manager)  # after the load, so nothing keeps it

    result = asyncio.run(service.switch_provider("openai", model="some-model"))
    manager.set_nested("ui.theme", "b")
    manager.save_settings()

    assert result == {"success": True, "provider": "openai", "model": "some-model"}
    assert asyncio.run(service.get_active_provider())["switched"] is True
    assert _saved(tmp_path) == {"ui": {"theme": "b"}}


def test_a_dotted_key_is_refused_as_a_top_level_key(tmp_path):
    manager = _manager(tmp_path, {})
    with pytest.raises(ValueError, match="set_nested"):
        manager.set("ui.theme", "b")
    manager.set("theme", "b")

    assert "ui.theme" not in manager.to_dict()
    assert manager.get("theme") == "b"
