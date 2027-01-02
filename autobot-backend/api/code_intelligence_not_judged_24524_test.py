# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A single-file scan of a file that was not read or parsed does not answer "no findings" (#24524)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from autobot_shared.security import path_validator
from code_intelligence.shared.suppression import ScanResults

_ROUTES = [
    ("scan_redis_file", "RedisOptimizer"),
    ("security_scan_file", "SecurityAnalyzer"),
    ("performance_scan_file", "PerformanceAnalyzer"),
]


@pytest.mark.parametrize(("route", "analyzer"), _ROUTES)
def test_a_file_that_was_not_analysed_is_refused(tmp_path, monkeypatch, route, analyzer):
    import api.code_intelligence as mod

    monkeypatch.setattr(path_validator, "PROJECT_ALLOWED_ROOTS", (str(tmp_path),))
    target = tmp_path / "broken.py"
    target.write_text("def broken(:\n", encoding="utf-8")
    failed = ScanResults()
    failed.files_not_analysed = 1

    with patch.object(mod, analyzer, lambda: SimpleNamespace(analyze_file=lambda _p: failed)):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(getattr(mod, route)(SimpleNamespace(file_path=str(target)), admin_check=True))

    assert refused.value.status_code == 400
    assert "not judged" in str(refused.value.detail)


@pytest.mark.parametrize(("route", "analyzer"), _ROUTES)
def test_a_rule_that_fails_is_not_reported_as_an_unreadable_file(tmp_path, monkeypatch, route, analyzer):
    import api.code_intelligence as mod

    monkeypatch.setattr(path_validator, "PROJECT_ALLOWED_ROOTS", (str(tmp_path),))
    target = tmp_path / "fine.py"
    target.write_text("x = 1\n", encoding="utf-8")
    failed = ScanResults()
    failed.files_not_analysed = 1
    failed.rule_failed = True

    with patch.object(mod, analyzer, lambda: SimpleNamespace(analyze_file=lambda _p: failed)):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(getattr(mod, route)(SimpleNamespace(file_path=str(target)), admin_check=True))

    assert refused.value.status_code == 500
    assert "a rule failed" in str(refused.value.detail)
    assert "could not be read" not in str(refused.value.detail)
