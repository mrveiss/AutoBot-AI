# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A scan whose bug prediction breaks keeps the file's analysis and says so in its stats (#22142)."""

from types import SimpleNamespace

import pytest

from api.codebase_analytics import analyzers, scanner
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
