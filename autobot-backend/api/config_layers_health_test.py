# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A config file that fails to load is named in the log and reported by health (#18843)."""

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
import yaml

from api import config_layers_health as probe
from api.system_health import KnownProbes, list_registered_probes
from config import loader
from config.manager import ConfigManager


@pytest.fixture(autouse=True)
def _no_failures(monkeypatch):
    monkeypatch.setattr(loader, "_LAYER_FAILURES", {})
    monkeypatch.setattr(probe, "get_config_manager", lambda: SimpleNamespace(get=lambda key: None))


def _nested(depth: int) -> dict:
    value: dict = {"leaf": 1}
    for level in range(depth, 0, -1):
        value = {f"k{level}": value}
    return value


def _health():
    return asyncio.run(probe._config_layers_health_probe())


_TOO_DEEP = ".".join(f"k{level}" for level in range(1, 12))


def test_a_too_deep_config_yaml_is_named_with_its_key_path_and_degrades_health(tmp_path, caplog):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(_nested(12)), encoding="utf-8")
    with caplog.at_level(logging.ERROR, logger=loader.__name__):
        assert "k1" not in loader.load_yaml_config(path)
    message = "\n".join(r.getMessage() for r in caplog.records if r.name == loader.__name__)
    assert str(path) in message and f"at {_TOO_DEEP}" in message

    degraded = _health()
    assert degraded.status == "degraded" and "config.yaml (ConfigTooDeepError)" in degraded.detail
    assert str(tmp_path) not in degraded.detail, "the health endpoint is public: no server path"

    path.write_text("a: 1\n", encoding="utf-8")
    assert loader.load_yaml_config(path)["a"] == 1
    assert _health().status == "ok", "a repaired file clears the finding on the next load"


@pytest.mark.parametrize(
    ("content", "reason", "kind"),
    [
        (_nested(12), f"at {_TOO_DEEP}", "ConfigTooDeepError"),
        (["a"], "the top level is a list, not a mapping", "ValueError"),
    ],
)
def test_settings_that_cannot_be_merged_stop_the_load_and_name_the_file(tmp_path, content, reason, kind):
    """Skipping them would let the next settings save overwrite the user's file with defaults."""
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        loader.load_json_settings(path)
    assert str(path) in str(caught.value) and str(caught.value).endswith(reason)
    assert f"settings.json ({kind})" in _health().detail

    path.write_text('{"a": 1}', encoding="utf-8")
    assert loader.load_json_settings(path) == {"a": 1}
    assert _health().status == "ok"


def test_a_missing_file_is_not_a_failure_and_clears_an_earlier_one(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("a: [", encoding="utf-8")
    loader.load_yaml_config(path)
    assert _health().status == "degraded"
    path.unlink()
    loader.load_yaml_config(path)
    assert _health().status == "ok"


def test_the_probe_itself_notices_a_broken_and_a_repaired_file(tmp_path, monkeypatch):
    """Nothing else in this worker reads config here, so only the probe can reload it."""
    path = tmp_path / "config.yaml"
    path.write_text("a: 1\n", encoding="utf-8")
    manager = ConfigManager(config_dir=str(tmp_path))
    manager.settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(probe, "get_config_manager", lambda: manager)

    def poll_when_stale():
        manager._sync_cache_timestamp = 0.0
        return _health()

    assert poll_when_stale().status == "ok"
    path.write_text("a: [", encoding="utf-8")
    assert poll_when_stale().status == "degraded"
    path.write_text("a: 1\n", encoding="utf-8")
    assert _health().status == "degraded", "inside the cache window the last load still stands"
    assert poll_when_stale().status == "ok"

    manager.settings_file.write_text("[]", encoding="utf-8")
    assert "settings.json (ValueError)" in poll_when_stale().detail, "a load that raises is reported, not a crash"


def test_a_reload_that_fails_outside_the_files_degrades_health(tmp_path, monkeypatch, caplog):
    """The defaults are built before a file is read, so nothing is recorded for one (e.g. a non-numeric port.llm)."""
    manager = ConfigManager(config_dir=str(tmp_path))
    manager.settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(probe, "get_config_manager", lambda: manager)

    def defaults():
        raise ValueError("invalid literal for int(): 'eleven'")

    monkeypatch.setattr(loader, "get_default_config", defaults)
    manager._sync_cache_timestamp = 0.0
    with caplog.at_level(logging.ERROR, logger=loader.__name__):
        health = _health()
    assert loader.config_layer_failures() == {}
    assert health.status == "degraded" and "config reload failed (ValueError)" in health.detail
    assert "eleven" not in health.detail, "the health endpoint is public: the message is only logged"
    assert any("eleven" in r.getMessage() for r in caplog.records if r.name == loader.__name__)


def test_the_depth_error_names_the_path_through_existing_keys():
    """The other branch: keys the base already has are merged, not inserted."""
    with pytest.raises(ValueError, match=r"at a\.b\.c$"):
        loader.deep_merge({"a": {"b": {"c": {}}}}, {"a": {"b": {"c": {}}}}, max_depth=2)


def test_the_probe_is_registered():
    assert KnownProbes.CONFIG_LAYERS.value in list_registered_probes()
