# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A name that holds dots stays one settings key when the keys are passed apart (#23759)."""

from config.loader import ENV_VAR_MAPPINGS
from config.manager import ConfigManager
from services.config_manager_writer import set_nested_and_save

_NAME = "jane.doe@example.com"


def test_a_dotted_name_is_saved_in_its_own_entry(tmp_path, monkeypatch):
    for name in ENV_VAR_MAPPINGS:
        monkeypatch.delenv(name, raising=False)
    manager = ConfigManager(config_dir=str(tmp_path))

    set_nested_and_save(manager, ("providers", _NAME, "model"), "first")

    reloaded = ConfigManager(config_dir=str(tmp_path))
    assert reloaded.get_nested(("providers", _NAME, "model")) == "first"
    assert set(reloaded.get_nested("providers")) == {_NAME}  # no entry made of a piece of the name
