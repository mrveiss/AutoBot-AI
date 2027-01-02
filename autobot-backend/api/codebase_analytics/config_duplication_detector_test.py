# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24632: every value the config duplicate detector hands on can be written as JSON."""

import json

from api.codebase_analytics.config_duplication_detector import detect_config_duplicates
from api.codebase_analytics.endpoints.duplicate_results import _convert_config_duplicates_to_array

SOURCE = """
from dataclasses import dataclass


@dataclass
class Settings:
    token: bytes = b"abcdef"
    turn: complex = 1234j
    ceiling: float = 1e999
    floor: float = -1e999
    surrogate: str = "ab\\ud800"
    wide: int = 0x1{zeros}
    offset: int = -7
    ratio: float = -2.5
    needed: str = ...
    required: str = Field(default=...)
    also_required: str = Field(...)
""".format(zeros="0" * 5000)


def _listed(tmp_path):
    for name in ("one.py", "two.py"):
        (tmp_path / name).write_text(SOURCE, encoding="utf-8")
    result = detect_config_duplicates(str(tmp_path))
    assert (result["files_scanned"], result["files_failed"]) == (2, 0)
    return _convert_config_duplicates_to_array(result["duplicates"])


def test_repeated_defaults_of_every_kind_are_listed_and_encode_as_the_route_does(tmp_path):
    listed = _listed(tmp_path)

    json.dumps(listed, ensure_ascii=False, allow_nan=False).encode("utf-8")
    values = [item["value"] for item in listed]
    for value in ("b'abcdef'", "1234j", "inf", "-inf", "'ab\\ud800'", hex(16**5000), -7, -2.5):
        assert value in values


def test_an_ellipsis_means_required_and_is_no_configuration_value(tmp_path):
    values = [item["value"] for item in _listed(tmp_path)]

    assert len(values) == 8 and None not in values
