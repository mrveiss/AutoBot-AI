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


@pytest.mark.parametrize(
    ("name", "dump", "load"),
    [
        ("config.yaml", yaml.safe_dump, loader.load_yaml_config),
        ("settings.json", json.dumps, loader.load_json_settings),
    ],
)
def test_a_too_deep_file_is_named_with_its_key_path_and_degrades_health(tmp_path, caplog, name, dump, load):
    path = tmp_path / name
    path.write_text(dump(_nested(12)), encoding="utf-8")
    with caplog.at_level(logging.ERROR, logger=loader.__name__):
        assert "k1" not in load(path)
    message = "\n".join(r.getMessage() for r in caplog.records if r.name == loader.__name__)
    assert str(path) in message and f"at {_TOO_DEEP}" in message

    degraded = _health()
    assert degraded.status == "degraded" and f"{name} (ValueError)" in degraded.detail
    assert str(tmp_path) not in degraded.detail, "the health endpoint is public: no server path"

    path.write_text(dump({"a": 1}), encoding="utf-8")
    assert load(path)["a"] == 1
    assert _health().status == "ok", "a repaired file clears the finding on the next load"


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
