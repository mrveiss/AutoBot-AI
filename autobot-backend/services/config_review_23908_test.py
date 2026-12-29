# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No config writer loses a stored credential or drops a stored mapping unasked (#23908, #17038)."""

import asyncio
import json

import pytest
import yaml

from config.config_removal import ConfigRemovalRefused
from config.loader import ENV_VAR_MAPPINGS, MAX_CONFIG_DEPTH, ConfigFileUnloadableError, require_loadable
from config.manager import ConfigManager
from services import config_merge, config_service
from services.config_service import ConfigService

_KEY = "dummy-23908-review"  # pragma: allowlist secret
_YAML = {"service": {"api_key": _KEY}, "backend": {"extra": {"a": 1, "b": {"c": 2}}}}


@pytest.fixture
def built(tmp_path, monkeypatch):
    for name in ENV_VAR_MAPPINGS:
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "config.yaml").write_text(yaml.dump(_YAML), encoding="utf-8")
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    manager = ConfigManager(config_dir=str(tmp_path))
    manager.settings.use_redis_cache = False
    for module in (config_merge, config_service):
        monkeypatch.setattr(module, "config_manager", manager)
    ConfigService.clear_cache()
    return manager


def _files(manager) -> tuple:
    return manager.base_config_file.read_bytes(), manager.settings_file.read_bytes()


def _emptied_by_async_save(manager) -> None:
    data = manager.to_dict()
    data["service"]["api_key"] = ""
    asyncio.run(manager.save_config_async("main", data))


def _emptied_by_yaml_save(manager) -> None:
    manager.set_nested("service.api_key", "")
    manager.save_config_to_yaml()


def _emptied_by_name_in_settings(manager) -> None:
    asyncio.run(manager.set_config_value_async("settings", "service.api_key", ""))


def _emptied_by_config_service(_manager) -> None:
    ConfigService._save_config_to_file({"service": {"api_key": ""}})


@pytest.mark.parametrize(
    "write",
    [_emptied_by_async_save, _emptied_by_yaml_save, _emptied_by_name_in_settings, _emptied_by_config_service],
)
def test_no_writer_empties_a_stored_credential(built, write):
    before = _files(built)

    with pytest.raises(ConfigRemovalRefused):
        write(built)

    assert _files(built) == before


def test_a_config_yaml_that_cannot_be_read_refuses_a_settings_save(built):
    built.base_config_file.write_text("{", encoding="utf-8")

    with pytest.raises(ConfigFileUnloadableError):
        with built.settings_write():
            built.set_nested("ui.theme", "dark")
            built.save_settings()

    assert json.loads(built.settings_file.read_text(encoding="utf-8")) == {}


def test_a_missing_config_yaml_stores_nothing(built):
    built.base_config_file.unlink()

    with built.settings_write():
        built.set_nested("ui.theme", "dark")
        built.save_settings()

    assert json.loads(built.settings_file.read_text(encoding="utf-8"))["ui"] == {"theme": "dark"}


@pytest.mark.parametrize("replacement", [None, "off", 3, []])
def test_a_mapping_is_not_replaced_by_a_value_unless_named(built, replacement):
    before = _files(built)

    with pytest.raises(ConfigRemovalRefused, match="backend.extra"):
        ConfigService.update_backend_settings({"extra": replacement})
    with pytest.raises(ConfigRemovalRefused, match="backend.extra"):
        ConfigService.save_full_config({"backend": {"extra": replacement}})

    assert _files(built) == before


def test_a_mapping_named_in_remove_goes(built):
    ConfigService.update_backend_settings({"extra": None}, remove=[("extra",)])

    assert "extra" not in yaml.safe_load(built.base_config_file.read_text(encoding="utf-8"))["backend"]


def test_an_edit_at_one_key_does_not_reach_its_yaml_alias(built):
    built.base_config_file.write_text("one: &shared\n  host: a\ntwo: *shared\n", encoding="utf-8")
    built.reload()

    built.set_nested("one.host", "b")
    built.save_config_to_yaml()

    stored = yaml.safe_load(built.base_config_file.read_text(encoding="utf-8"))
    assert stored["one"] == {"host": "b"} and stored["two"] == {"host": "a"}


def test_a_config_file_nested_too_deep_is_named_with_the_limit_and_the_key(tmp_path):
    path = tmp_path / "config.yaml"
    nested = "x"
    for _ in range(MAX_CONFIG_DEPTH + 2):
        nested = {"deep": nested}
    path.write_text(yaml.safe_dump(nested), encoding="utf-8")
    with pytest.raises(ConfigFileUnloadableError, match=rf"config\.yaml .*{MAX_CONFIG_DEPTH} at deep\.deep"):
        require_loadable(path)
