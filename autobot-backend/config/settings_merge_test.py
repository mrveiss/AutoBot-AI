# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A save from a stale copy keeps what another process saved in the meantime (#18233)."""

import json

from config.manager import ConfigManager
from config.settings_merge import merge_external


def _manager(tmp_path, saved):
    (tmp_path / "settings.json").write_text(json.dumps(saved), encoding="utf-8")
    return ConfigManager(config_dir=str(tmp_path))


def _saved(tmp_path):
    return json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))


def test_a_stale_save_does_not_restore_a_choice_another_process_removed(tmp_path):
    stale = _manager(tmp_path, {"transcriber": {"asr_provider": "google"}, "ui": {"theme": "a"}})
    admin = ConfigManager(config_dir=str(tmp_path))
    admin.set_nested("transcriber.asr_provider", "none")
    admin.save_settings()

    stale.set_nested("ui.theme", "b")
    stale.save_settings()

    assert _saved(tmp_path)["transcriber"]["asr_provider"] == "none"
    assert _saved(tmp_path)["ui"]["theme"] == "b"


def test_the_same_holds_for_a_second_save_and_for_a_removed_key(tmp_path):
    stale = _manager(tmp_path, {"a": {"x": 1, "y": 1}, "b": 1})
    (tmp_path / "settings.json").write_text(json.dumps({"a": {"x": 2}, "b": 1}), encoding="utf-8")

    stale.save_settings()
    stale.save_settings()

    assert _saved(tmp_path)["a"] == {"x": 2}


def test_an_explicit_set_wins_even_when_it_equals_the_stale_value(tmp_path):
    stale = _manager(tmp_path, {"transcriber": {"asr_provider": "google"}})
    (tmp_path / "settings.json").write_text(json.dumps({"transcriber": {"asr_provider": "none"}}), encoding="utf-8")

    stale.set_nested("transcriber.asr_provider", "google")
    stale.save_settings()

    assert _saved(tmp_path)["transcriber"]["asr_provider"] == "google"


def test_a_value_changed_here_without_a_setter_is_kept():
    ours = {"list": [1, 2], "other": "old"}

    merge_external(
        ours, {"list": [1], "other": "old"}, {"list": [1], "other": "old"}, {"list": [3], "other": "new"}, set()
    )

    assert ours == {"list": [1, 2], "other": "new"}
