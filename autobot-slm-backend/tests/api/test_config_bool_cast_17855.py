# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stored ``bool`` config value is read with the shared truthy set (#17855)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_config_log_keys_only_20485 import config_mod  # noqa: E402,F401  (fixture)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("on", True), (" ON ", True), ("1", True), ("true", True), ("yes", True), ("", False), ("ture", False),
     ("off", False), (None, None)],
)  # fmt: skip
def test_a_bool_config_value(config_mod, raw, expected):  # noqa: F811
    assert config_mod._cast_config_value(raw, "bool") is expected
