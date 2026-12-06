# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A settings save merges into the persisted config; omitted keys survive (#19802)."""

from types import SimpleNamespace

import pytest
import yaml

from services import config_merge
from services.config_merge import merge_into_persisted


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
