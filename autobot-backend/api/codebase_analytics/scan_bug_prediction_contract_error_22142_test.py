# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A scan whose bug prediction breaks keeps the file's analysis and says so in its stats (#22142)."""

import logging
from types import SimpleNamespace

import pytest

from api.codebase_analytics import analyzers
from api.codebase_analytics import bug_prediction_scope as scope
from api.codebase_analytics import scanner
from autobot_shared.isolated_git import make_repo

SOURCE = "class Greeter:\n    pass\n\n\ndef greet():\n    return 1\n"


class _BrokenPredictor:
    """A predictor whose result lacks what the scan reads: a contract error, not a bad file."""

    def __init__(self, root: str):
        self.root = root

    def analyze_file(self, file_path: str):
        raise AttributeError("'FileRiskAssessment' object has no attribute 'overall_risk'")


@pytest.fixture
def broken_prediction(monkeypatch):
    monkeypatch.setattr(analyzers, "_analyzers_available", True)
    monkeypatch.setattr(analyzers, "BugPredictor", _BrokenPredictor)
    monkeypatch.setattr(analyzers, "_run_anti_pattern_analysis", lambda file_path: [])
    monkeypatch.setattr(analyzers, "_run_performance_analysis", lambda file_path: [])
    monkeypatch.setattr(scanner, "INCREMENTAL_INDEXING_ENABLED", False)


@pytest.fixture
def repo(tmp_path):
    make_repo(tmp_path)
    (tmp_path / "m.py").write_text(SOURCE, encoding="utf-8")
    return tmp_path


async def _scan(root):
    return await scanner.scan_codebase(str(root), redis_client=None)


@pytest.mark.asyncio
async def test_a_contract_error_keeps_the_files_analysis_and_is_counted(repo, broken_prediction, caplog):
    result = await _scan(repo)

    assert {f["name"] for f in result["all_functions"]} >= {"greet"}
    assert {c["name"] for c in result["all_classes"]} >= {"Greeter"}
    assert not [p for p in result["all_problems"] if p["type"] == "parse_error"]
    assert result["stats"]["bug_prediction_contract_errors"] >= 1
    assert any("Bug prediction is broken" in w for w in result["stats"]["warnings"])
    assert len([r for r in caplog.records if r.exc_info and "Bug prediction is broken" in r.getMessage()]) == 1


@pytest.mark.asyncio
async def test_a_later_scan_of_the_same_root_starts_from_zero(repo, broken_prediction, monkeypatch):
    first = await _scan(repo)
    monkeypatch.setattr(_BrokenPredictor, "analyze_file", lambda self, path: SimpleNamespace(risk_score=1))
    second = await _scan(repo)

    assert first["stats"]["bug_prediction_contract_errors"] >= 1
    assert second["stats"]["bug_prediction_contract_errors"] == 0
    assert first["stats"]["warnings"] and not second["stats"]["warnings"]


@pytest.mark.asyncio
async def test_the_scan_run_does_not_outlive_its_scan(repo, broken_prediction, monkeypatch):
    assert scope._scan_run.get() is None
    await _scan(repo)
    assert scope._scan_run.get() is None, "back to the default after a scan that finished"

    async def _fails(*args, **kwargs):
        raise RuntimeError("scan failed")

    monkeypatch.setattr(scanner, "_scan_files", _fails)
    with pytest.raises(RuntimeError):
        await scanner._scan_and_process(repo, {}, None, None, None, None)
    assert scope._scan_run.get() is None, "and after one that raised"


def test_a_contract_error_outside_any_scan_run_is_counted_not_dropped(caplog):
    scope._scan_run.set(None)
    before = scope._unscoped_run.contract_errors

    with caplog.at_level(logging.WARNING, logger=scope.logger.name):
        assert scope.record_contract_error() == before + 1
        assert scope.record_contract_error() == before + 2

    warned = [r for r in caplog.records if r.levelno == logging.WARNING and "outside any scan run" in r.getMessage()]
    assert len(warned) == 2, "every unscoped hit warns, not only the first"
    assert scope._unscoped_run.contract_errors == before + 2
