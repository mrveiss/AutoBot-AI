# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No config writer stores a value that came only from the environment or the defaults (#23716).

Each writer runs over real files with a dummy secret in the environment.
"""

from __future__ import annotations

import asyncio

import pytest
import yaml

from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER, redact_nested
from config.loader import ENV_VAR_MAPPINGS
from config.manager import ConfigManager
from services import config_merge, config_service
from services.config_masks import MaskedValueError
from services.config_rollback import apply_snapshot
from services.config_service import ConfigService

_SECRET = "dummy-" + "value-23716"  # not a credential  # pragma: allowlist secret
_REMOTE = "http://remote.example.test:11434"
_HELD = {"custom": {"keep": 1}, "memory": {"redis": {"password": "an-older-copy"}}}  # pragma: allowlist secret


@pytest.fixture
def manager(tmp_path, monkeypatch):
    """A real manager over two files in ``tmp_path``, with the secret and a remote Ollama URL in the environment."""
    for name in ENV_VAR_MAPPINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AUTOBOT_REDIS_PASSWORD", _SECRET)
    monkeypatch.setenv("AUTOBOT_OLLAMA_ENDPOINT", _REMOTE)
    (tmp_path / "config.yaml").write_text(yaml.dump(_HELD), encoding="utf-8")
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    built = ConfigManager(config_dir=str(tmp_path))
    built.settings.use_redis_cache = False
    assert built.get_nested("memory.redis.password") == _SECRET  # positive control: memory does hold it
    for module in (config_service, config_merge):
        monkeypatch.setattr(module, "config_manager", built)
    monkeypatch.setattr("config.config_manager", built, raising=False)
    ConfigService.clear_cache()
    yield built
    ConfigService.clear_cache()


def _save_settings(manager):
    manager.set_nested("ui.theme", "new")
    manager.save_settings()


def _to_yaml(manager):
    manager.set_nested("ui.theme", "new")
    manager.save_config_to_yaml()


def _save_whole(config_type):
    """A caller that hands the whole merged configuration back with one value changed."""

    def _write(manager):
        data = manager.to_dict()
        data.setdefault("ui", {})["theme"] = "new"
        asyncio.run(manager.save_config_async(config_type, data))

    return _write


def _set_one(config_type):
    return lambda manager: asyncio.run(manager.set_config_value_async(config_type, "ui.theme", "new"))


def _full(manager):
    ConfigService.save_full_config({**ConfigService.get_full_config(), "ui": {"theme": "new"}})


def _rollback(manager):
    apply_snapshot("system", "config", {"ui": {"theme": "new"}}, {"ui": {"theme": "old"}})


def _backend(manager):
    ConfigService.update_backend_settings({**ConfigService.get_backend_settings(), "timeout": 17})


def _redis(manager):
    ConfigService.update_redis_config({**ConfigService.get_redis_config(), "priority": 3})


def _sync(manager):
    echoed = {"memory": manager.to_dict()["memory"], "ui": {"theme": "new"}}
    config_merge.merge_sync_into_settings(manager.settings_file, echoed, ConfigService)


_THEME = (("ui", "theme"), "new")
_MODEL = (("backend", "llm", "local", "providers", "ollama", "selected_model"), "chosen:model")
_WRITERS = {
    "save_settings": (_save_settings, "settings.json", _THEME),
    "save_config_to_yaml": (_to_yaml, "config.yaml", _THEME),
    "update_llm_model": (lambda manager: manager.update_llm_model("chosen:model"), "config.yaml", _MODEL),
    "save_config_async-main": (_save_whole("main"), "config.yaml", _THEME),
    "save_config_async-settings": (_save_whole("settings"), "settings.json", _THEME),
    "set_config_value_async-main": (_set_one("main"), "config.yaml", _THEME),
    "set_config_value_async-settings": (_set_one("settings"), "settings.json", _THEME),
    "save_full_config": (_full, "config.yaml", _THEME),
    "rollback": (_rollback, "config.yaml", _THEME),
    "update_backend_settings": (_backend, "config.yaml", (("backend", "timeout"), 17)),
    "update_redis_config": (_redis, "config.yaml", (("task_transport", "redis", "priority"), 3)),
    "settings_sync": (_sync, "settings.json", _THEME),
}


@pytest.mark.parametrize("write,file_name,change", _WRITERS.values(), ids=_WRITERS.keys())
def test_a_writer_stores_the_change_and_nothing_from_the_environment(manager, tmp_path, write, file_name, change):
    write(manager)

    for path in (tmp_path / "config.yaml", tmp_path / "settings.json"):
        text = path.read_text(encoding="utf-8")
        assert _SECRET not in text
        assert "remote.example.test" not in text

    stored = yaml.safe_load((tmp_path / file_name).read_text(encoding="utf-8"))
    keys, value = change
    for key in keys:
        stored = stored[key]
    assert stored == value

    held = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    assert held["custom"] == {"keep": 1}
    assert held["memory"]["redis"]["password"] == "an-older-copy"  # pragma: allowlist secret


def test_a_value_a_person_chooses_is_stored_although_it_equals_the_view(manager, tmp_path):
    view = ConfigService.get_full_config()

    ConfigService.save_full_config(view, chosen={("ui", "theme")})

    stored = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    assert stored["ui"] == {"theme": view["ui"]["theme"]}


def _file_of(tmp_path, config_type: str) -> dict:
    name = "config.yaml" if config_type == "main" else "settings.json"
    return yaml.safe_load((tmp_path / name).read_text(encoding="utf-8"))


def _set(manager, config_type: str, key: str, value) -> None:
    asyncio.run(manager.set_config_value_async(config_type, key, value))


@pytest.mark.parametrize("replacement", [{}, {"kept": 2}], ids=["empty", "smaller"])
@pytest.mark.parametrize("config_type", ["main", "settings"])
def test_a_mapping_set_by_name_replaces_what_was_there(manager, tmp_path, config_type, replacement):
    _set(manager, config_type, "custom.options", {"old": 1, "kept": 2})

    _set(manager, config_type, "custom.options", replacement)

    assert _file_of(tmp_path, config_type)["custom"]["options"] == replacement
    manager.reload()
    assert manager.get_nested("custom.options") == replacement
    assert manager.get_nested("custom.keep") == 1


@pytest.mark.parametrize("replacement", [{}, {"kept": 2}], ids=["empty", "smaller"])
def test_the_sync_writer_replaces_a_mapping_too(manager, tmp_path, replacement):
    _set(manager, "main", "custom.options", {"old": 1, "kept": 2})
    manager.reload()

    manager.set_nested("custom.options", replacement)
    manager.save_config_to_yaml()

    assert _file_of(tmp_path, "main")["custom"]["options"] == replacement


def test_a_partial_save_still_keeps_the_fields_it_omits(manager, tmp_path):
    asyncio.run(manager.save_config_async("main", {"custom": {"added": 2}}))

    assert _file_of(tmp_path, "main")["custom"] == {"keep": 1, "added": 2}


def test_a_replaced_mapping_sent_back_as_shown_stores_no_environment_value_or_mask(manager, tmp_path):
    shown = redact_nested(manager.get_nested("memory"))
    assert shown["redis"]["password"] == REDACTED_PLACEHOLDER  # positive control

    _set(manager, "main", "memory", shown)
    _set(manager, "main", "memory.redis.password", REDACTED_PLACEHOLDER)

    text = (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert _SECRET not in text and REDACTED_PLACEHOLDER not in text
    assert _file_of(tmp_path, "main")["memory"]["redis"]["password"] == "an-older-copy"  # pragma: allowlist secret


def test_a_mask_with_nothing_behind_it_refuses_the_replacement(manager, tmp_path):
    before = (tmp_path / "config.yaml").read_bytes()

    with pytest.raises(MaskedValueError):
        _set(manager, "main", "custom.options", {"token": REDACTED_PLACEHOLDER})

    assert (tmp_path / "config.yaml").read_bytes() == before
