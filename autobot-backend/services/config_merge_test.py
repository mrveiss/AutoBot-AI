# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A settings save merges into the persisted config; omitted keys survive (#19802)."""

import copy
import json
from types import SimpleNamespace

import pytest
import yaml

import services.config_service as config_service_module
from services import config_merge
from services.config_merge import merge_into_persisted
from services.config_rollback import apply_snapshot
from services.config_service import ConfigService
from testkit.file_backed_config import FileBackedConfigManager


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    monkeypatch.setattr(config_merge, "config_manager", SimpleNamespace(base_config_file=path))
    return path


def _write(path, data):
    path.write_text(yaml.dump(data), encoding="utf-8")


def test_key_absent_from_payload_survives(config_file):
    _write(config_file, {"llm": {"model": "a"}, "voice": {"enabled": True}})
    assert merge_into_persisted({"llm": {"model": "b"}})["voice"] == {"enabled": True}


def test_payload_key_overrides_disk(config_file):
    _write(config_file, {"llm": {"model": "a"}})
    assert merge_into_persisted({"llm": {"model": "b"}})["llm"]["model"] == "b"


def test_nested_dicts_merge(config_file):
    _write(config_file, {"llm": {"model": "a", "temperature": 0.2}})
    assert merge_into_persisted({"llm": {"model": "b"}})["llm"] == {"model": "b", "temperature": 0.2}


def test_missing_file_saves_payload_as_is(config_file):
    assert merge_into_persisted({"llm": {"model": "b"}}) == {"llm": {"model": "b"}}


def test_empty_file_saves_payload_as_is(config_file):
    config_file.write_text("", encoding="utf-8")
    assert merge_into_persisted({"llm": {"model": "b"}}) == {"llm": {"model": "b"}}


def test_list_values_are_replaced_not_concatenated(config_file):
    _write(config_file, {"llm": {"fallbacks": ["a", "b"]}})
    assert merge_into_persisted({"llm": {"fallbacks": ["c"]}})["llm"]["fallbacks"] == ["c"]


def test_corrupt_yaml_raises(config_file):
    config_file.write_text("llm: [unclosed", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        merge_into_persisted({"llm": {"model": "b"}})


def test_non_mapping_root_raises(config_file):
    config_file.write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not a mapping"):
        merge_into_persisted({"llm": {"model": "b"}})


@pytest.fixture
def service_on_disk(tmp_path, monkeypatch):
    """ConfigService and the merge reader both pointed at one temp config.yaml (#13083/#13084)."""
    manager = FileBackedConfigManager(tmp_path / "config.yaml")
    monkeypatch.setattr(config_service_module, "config_manager", manager)
    monkeypatch.setattr(config_merge, "config_manager", manager)
    ConfigService.clear_cache()
    yield manager
    ConfigService.clear_cache()


def _disk(manager):
    return yaml.safe_load(manager.base_config_file.read_text(encoding="utf-8"))


def test_save_full_config_merges_over_the_persisted_file(service_on_disk):
    _write(service_on_disk.base_config_file, {"llm": {"model": "a"}, "voice": {"enabled": True}})
    ConfigService.save_full_config({"llm": {"model": "b"}})
    assert _disk(service_on_disk) == {"llm": {"model": "b"}, "voice": {"enabled": True}}


def test_save_full_config_without_merge_replaces_the_file(service_on_disk):
    _write(service_on_disk.base_config_file, {"llm": {"model": "a"}, "voice": {"enabled": True}})
    ConfigService.save_full_config({"llm": {"model": "b"}}, merge=False)
    assert _disk(service_on_disk) == {"llm": {"model": "b"}}


def test_rollback_deletes_a_key_the_revision_removed(service_on_disk, monkeypatch):
    # rollback restores the revision's after state, so a key absent from it is deleted
    before = {"llm": {"model": "a", "extra": "X"}}
    ConfigService.save_full_config(before)
    assert _disk(service_on_disk)["llm"]["extra"] == "X"
    monkeypatch.setattr(ConfigService, "get_full_config", service_on_disk.to_dict)
    apply_snapshot("system", "config", {"llm": {"model": "a"}}, before)
    assert "extra" not in _disk(service_on_disk)["llm"]


def test_rollback_keeps_persisted_sections_absent_from_get_full_config(service_on_disk, monkeypatch):
    persisted = {"telemetry": {"enabled": False}, "timeouts": {"http": 7}, "llm": {"model": "a", "extra": "X"}}
    _write(service_on_disk.base_config_file, persisted)
    monkeypatch.setattr(ConfigService, "get_full_config", lambda: {"llm": {"model": "a", "extra": "X"}})
    apply_snapshot("system", "config", {"llm": {"model": "a"}}, {"llm": {"model": "a", "extra": "X"}})
    disk = _disk(service_on_disk)
    assert disk["telemetry"] == {"enabled": False}
    assert disk["timeouts"] == {"http": 7}
    assert disk["llm"] == {"model": "a"}


_RESOLVED = "http://gpu.example.test:11434"


def _address_view():
    """What the settings view reports: every Ollama address resolved from the environment and defaults."""
    providers = {"ollama": {"endpoint": f"{_RESOLVED}/api/generate", "host": _RESOLVED}}
    return {"ollama": {"endpoint": _RESOLVED}, "unified": {"local": {"providers": providers}}}


def test_a_full_config_round_trip_does_not_store_the_resolved_address(service_on_disk):
    stored = {"backend": {"llm": {"ollama": {"endpoint": "http://127.0.0.1:11434"}}}}
    _write(service_on_disk.base_config_file, stored)
    service_on_disk.llm_config = _address_view()

    ConfigService.save_full_config(ConfigService.get_full_config())

    llm = _disk(service_on_disk)["backend"]["llm"]
    assert llm["ollama"]["endpoint"] == "http://127.0.0.1:11434"
    assert llm["unified"]["local"]["providers"]["ollama"] == {}


def test_an_address_the_person_changed_is_stored(service_on_disk):
    service_on_disk.llm_config = _address_view()
    payload = copy.deepcopy(ConfigService.get_full_config())
    payload["backend"]["llm"]["ollama"]["endpoint"] = "http://typed.example.test:11434"

    ConfigService.save_full_config(payload)

    assert _disk(service_on_disk)["backend"]["llm"]["ollama"] == {"endpoint": "http://typed.example.test:11434"}


def test_an_edit_back_to_a_cached_value_is_not_reverted(service_on_disk):
    """Another worker changed the address after this process cached its view (#18357)."""
    service_on_disk.llm_config = _address_view()
    stale = copy.deepcopy(ConfigService.get_full_config())
    moved = _address_view()
    moved["ollama"]["endpoint"] = "http://moved.example.test:11434"
    service_on_disk.llm_config = moved

    ConfigService.save_full_config(stale)

    assert _disk(service_on_disk)["backend"]["llm"]["ollama"]["endpoint"] == _RESOLVED


def test_a_settings_sync_does_not_store_the_resolved_address(service_on_disk, tmp_path):
    path = tmp_path / "settings.json"
    service_on_disk.llm_config = _address_view()

    config_merge.merge_sync_into_settings(path, {"backend": {"llm": _address_view()}}, ConfigService)

    assert json.loads(path.read_text(encoding="utf-8"))["backend"]["llm"]["ollama"] == {}
