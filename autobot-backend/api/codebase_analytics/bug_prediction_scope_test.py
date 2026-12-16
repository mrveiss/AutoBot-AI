# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Scan-time bug prediction is scoped to each source's own repository (#22133)."""

import logging
import sys
from pathlib import Path

import pytest

from api.codebase_analytics import bug_prediction_scope as scope
from autobot_shared.isolated_git import make_repo
from tests._real_bug_predictor import load_real_bug_predictor


@pytest.fixture(autouse=True)
def _fresh_cache():
    scope._scan_run.set(None)
    scope._cache.clear()
    yield
    scope._cache.clear()
    scope._scan_run.set(None)


def _repo(path: Path) -> Path:
    make_repo(path)
    (path / "m.py").write_text("x = 1\n", encoding="utf-8")
    return path


class _Predictor:
    """Stands in for BugPredictor: the finding names the repository it was built for."""

    def __init__(self, root: str):
        self.root = root

    def analyze_file(self, file_path: str):
        bug_predictor = load_real_bug_predictor()
        return bug_predictor.FileRiskAssessment(
            file_path=file_path,
            risk_score=90,
            risk_level=bug_predictor.RiskLevel.CRITICAL,
            recommendation=f"built for {self.root}",
        )


def test_two_sources_in_one_process_each_use_their_own_repository(tmp_path):
    a, b = _repo(tmp_path / "a"), _repo(tmp_path / "b")

    found_a = scope.run_bug_prediction(str(a / "m.py"), a, _Predictor)
    found_b = scope.run_bug_prediction(str(b / "m.py"), b, _Predictor)
    again_a = scope.run_bug_prediction(str(a / "m.py"), a, _Predictor)

    assert found_a[0]["suggestion"] == f"built for {a.resolve()}"
    assert found_b[0]["suggestion"] == f"built for {b.resolve()}"
    assert again_a == found_a
    assert scope.predictor_for_root(a, _Predictor) is not scope.predictor_for_root(b, _Predictor)


def test_a_root_builds_one_predictor_for_all_its_files(tmp_path):
    a = _repo(tmp_path / "a")
    built = []

    def factory(root):
        built.append(root)
        return _Predictor(root)

    for _ in range(3):
        scope.run_bug_prediction(str(a / "m.py"), a, factory)

    assert built == [str(a.resolve())]


def test_a_checkout_without_git_under_a_parent_repo_gets_none_and_a_warning(tmp_path, caplog):
    parent = _repo(tmp_path / "parent")
    child = parent / "vendored"
    child.mkdir()
    (child / "m.py").write_text("x = 1\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=scope.logger.name):
        found = scope.run_bug_prediction(str(child / "m.py"), child, _Predictor)

    assert found == []
    assert any(r.levelno == logging.WARNING and "not a git repository" in r.getMessage() for r in caplog.records)


def test_a_rejected_root_warns_once_per_scan_not_per_file(tmp_path, caplog):
    bare = tmp_path / "bare"
    bare.mkdir()

    with caplog.at_level(logging.WARNING, logger=scope.logger.name):
        for _ in range(3):
            scope.run_bug_prediction(str(bare / "m.py"), bare, _Predictor)

    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_a_missing_scan_root_yields_none(caplog):
    with caplog.at_level(logging.WARNING, logger=scope.logger.name):
        assert scope.run_bug_prediction("m.py", None, _Predictor) == []
    assert any("no source root" in r.getMessage() for r in caplog.records)


def test_a_per_file_error_is_logged_with_its_traceback_and_counted(tmp_path, caplog):
    a = _repo(tmp_path / "a")

    class _Raises(_Predictor):
        def analyze_file(self, file_path):
            raise ValueError("not under the project root")

    class _Unreadable(_Predictor):
        def analyze_file(self, file_path):
            raise OSError("cannot read")

    run = scope.begin_scan(a)
    with caplog.at_level(logging.WARNING, logger=scope.logger.name):
        assert scope.run_bug_prediction(str(tmp_path / "elsewhere.py"), a, _Raises) == []
        assert scope.run_bug_prediction(str(a / "m.py"), a, _Unreadable) == []
    assert any(r.exc_info and "not under the project root" in str(r.exc_info[1]) for r in caplog.records)
    assert run.failed_files == 2
    assert scope.begin_scan(a).failed_files == 0, "a new scan run starts at zero"
    assert run.failed_files == 2, "and does not reset the run before it"


@pytest.mark.parametrize("error", [AttributeError("no overall_risk"), TypeError("bad compare"), NameError("x")])
def test_a_contract_error_propagates_and_is_not_counted_as_a_file_failure(tmp_path, error):
    a = _repo(tmp_path / "a")

    class _Broken(_Predictor):
        def analyze_file(self, file_path):
            raise error

    run = scope.begin_scan(a)
    with pytest.raises(type(error)):
        scope.run_bug_prediction(str(a / "m.py"), a, _Broken)
    assert run.failed_files == 0


def test_the_cache_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(scope, "BUG_PREDICTOR_CACHE_SIZE", 2)
    roots = [_repo(tmp_path / n) for n in ("a", "b", "c")]

    for r in roots:
        scope.predictor_for_root(r, _Predictor)

    assert list(scope._cache) == [str(roots[1]), str(roots[2])]


def test_a_root_rejected_in_one_scan_is_accepted_in_the_next_after_git_init(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "m.py").write_text("x = 1\n", encoding="utf-8")
    scope.begin_scan(src)
    assert scope.run_bug_prediction(str(src / "m.py"), src, _Predictor) == []

    make_repo(src)
    assert scope.run_bug_prediction(str(src / "m.py"), src, _Predictor) == []  # same scan: cached
    scope.begin_scan(src)

    assert scope.run_bug_prediction(str(src / "m.py"), src, _Predictor)[0]["suggestion"] == f"built for {src.resolve()}"


def test_two_spellings_of_one_root_build_one_predictor(tmp_path):
    a = _repo(tmp_path / "a")
    built = []

    def factory(root):
        built.append(root)
        return _Predictor(root)

    scope.run_bug_prediction(str(a / "m.py"), a, factory)
    scope.run_bug_prediction(str(a / "m.py"), tmp_path / "a" / ".." / "a", factory)

    assert len(built) == 1


def test_an_unexpected_constructor_failure_yields_no_findings_and_a_warning(tmp_path, caplog):
    a = _repo(tmp_path / "a")

    def factory(root):
        raise RuntimeError("boom")

    with caplog.at_level(logging.WARNING, logger=scope.logger.name):
        assert scope.run_bug_prediction(str(a / "m.py"), a, factory) == []
    assert any("RuntimeError" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)


@pytest.mark.parametrize("raw, expected", [("", 8), ("many", 8), ("0", 1), ("-4", 1), ("3", 3)])
def test_the_cache_size_setting_never_fails_the_import(monkeypatch, raw, expected):
    """A blank or malformed AUTOBOT_BUG_PREDICTOR_CACHE_SIZE falls back to 8 (minimum 1) instead of raising."""
    import importlib.util

    monkeypatch.setenv("AUTOBOT_BUG_PREDICTOR_CACHE_SIZE", raw)
    spec = importlib.util.spec_from_file_location("_bug_prediction_scope_fresh", scope.__file__)
    fresh = importlib.util.module_from_spec(spec)
    # @dataclass resolves sys.modules[cls.__module__], so the fresh copy must be registered.
    monkeypatch.setitem(sys.modules, spec.name, fresh)
    spec.loader.exec_module(fresh)
    assert fresh.BUG_PREDICTOR_CACHE_SIZE == expected
