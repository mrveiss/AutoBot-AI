# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A read, or a generated JWT secret, never becomes a settings change that a later save writes (#23725)."""

from types import SimpleNamespace

import pytest

from config.loader import ENV_VAR_MAPPINGS
from config.settings_merge_test import _manager, _saved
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
