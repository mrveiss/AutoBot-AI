# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The consistency analyzer's route pattern reads an empty path (#12745)."""

from __future__ import annotations

import asyncio
import importlib
import pathlib
import sys

_SRC = pathlib.Path(__file__).resolve().parent


def test_a_route_declared_with_the_empty_path_is_listed(monkeypatch):
    for entry in (_SRC.parents[2], _SRC.parents[1], _SRC):
        monkeypatch.syspath_prepend(str(entry))
    sys.modules.pop("api_consistency_analyzer", None)
    analyzer = importlib.import_module("api_consistency_analyzer").APIConsistencyAnalyzer()
    source = '@router.post("")\nasync def create(): ...\n'

    found = asyncio.run(analyzer._extract_endpoints_with_regex("things.py", source, source.splitlines()))

    assert [(e.method, e.path) for e in found] == [("POST", "")]
