# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A settings.json write does not blank a credential in effect, wherever it is stored (#23908, #17038)."""

import json

import pytest
import yaml

from config.config_removal import ConfigRemovalRefused
from config.manager import ConfigManager
from services import config_merge, config_service

_STORED = {"service": {"api_key": "dummy-23908-yaml"}}  # pragma: allowlist secret
_EMPTIED = {"service": {"api_key": ""}}


@pytest.fixture
def built(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text(yaml.dump(_STORED), encoding="utf-8")
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    manager = ConfigManager(config_dir=str(tmp_path))
    manager.settings.use_redis_cache = False
    for module in (config_merge, config_service):
        monkeypatch.setattr(module, "config_manager", manager)
    return manager


def test_a_sync_that_empties_a_yaml_only_credential_is_refused(built):
    with pytest.raises(ConfigRemovalRefused):
        config_merge.merge_sync_into_settings(built.settings_file, _EMPTIED, config_service.ConfigService)

    assert json.loads(built.settings_file.read_text(encoding="utf-8")) == {}


def test_a_set_and_save_that_empties_a_yaml_only_credential_is_refused(built):
    with pytest.raises(ConfigRemovalRefused):
        with built.settings_write():
            built.set_nested("service.api_key", "")
            built.save_settings()

    assert json.loads(built.settings_file.read_text(encoding="utf-8")) == {}
    assert built.get_nested("service.api_key") == _STORED["service"]["api_key"]


def test_a_set_and_save_of_a_new_credential_is_stored(built):
    with built.settings_write():
        built.set_nested("service.api_key", "dummy-23908-new")
        built.save_settings()

    held = json.loads(built.settings_file.read_text(encoding="utf-8"))
    assert held["service"]["api_key"] == "dummy-23908-new"  # pragma: allowlist secret
