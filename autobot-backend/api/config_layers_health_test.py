# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A config file that fails to load is named in the log and reported by health (#18843)."""

import asyncio
import json
import logging

import pytest
import yaml

from api import config_layers_health as probe
from api.system_health import KnownProbes, list_registered_probes
from config import loader


@pytest.fixture(autouse=True)
def _no_failures(monkeypatch):
    monkeypatch.setattr(loader, "_LAYER_FAILURES", {})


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
    assert degraded.status == "degraded" and "config.yaml (ValueError)" in degraded.detail
    assert str(tmp_path) not in degraded.detail, "the health endpoint is public: no server path"

    path.write_text("a: 1\n", encoding="utf-8")
    assert loader.load_yaml_config(path)["a"] == 1
    assert _health().status == "ok", "a repaired file clears the finding on the next load"


@pytest.mark.parametrize(
    ("content", "reason"),
    [(_nested(12), f"at {_TOO_DEEP}"), (["a"], "the top level is a list, not a mapping")],
)
def test_settings_that_cannot_be_merged_stop_the_load_and_name_the_file(tmp_path, content, reason):
    """Skipping them would let the next settings save overwrite the user's file with defaults."""
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        loader.load_json_settings(path)
    assert str(path) in str(caught.value) and str(caught.value).endswith(reason)
    assert "settings.json (ValueError)" in _health().detail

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


def test_the_depth_error_names_the_path_through_existing_keys():
    """The other branch: keys the base already has are merged, not inserted."""
    with pytest.raises(ValueError, match=r"at a\.b\.c$"):
        loader.deep_merge({"a": {"b": {"c": {}}}}, {"a": {"b": {"c": {}}}}, max_depth=2)


def test_the_probe_is_registered():
    assert KnownProbes.CONFIG_LAYERS.value in list_registered_probes()
