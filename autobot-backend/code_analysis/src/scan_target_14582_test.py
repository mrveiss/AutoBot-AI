# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The code-analysis tools scan the target they are given, and an empty scan is an error (#14582)."""

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from autobot_shared.async_compat import run_or_schedule
from code_analysis.src import scan_target as target

_SUITE = Path(__file__).resolve().parents[1]
_BACKEND = _SUITE.parent
_REPO = _BACKEND.parent
_STALE = ('"src/**/', '"backend/**/')


def _tree(root: Path, *rels: str) -> None:
    for rel in rels:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")


def _run(script: str, cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """Run a real script as ``run_code_analysis.py`` does: working directory = target."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(str(p) for p in (_REPO, _BACKEND, _SUITE / "src"))
    return subprocess.run(
        [sys.executable, str(_SUITE / "scripts" / script), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_the_default_target_finds_code_in_any_layout(tmp_path: Path):
    _tree(tmp_path, "autobot-backend/service.py", "venv/lib/vendored.py")
    found = [p.relative_to(tmp_path).as_posix() for p in target.matching_files(tmp_path, target.PYTHON_PATTERNS)]
    assert found == ["autobot-backend/service.py"]
    assert target.scan_target(argv=["--root", str(tmp_path)]) == (str(tmp_path), list(target.PYTHON_PATTERNS))


def test_a_target_with_only_skipped_files_is_an_error(tmp_path: Path):
    _tree(tmp_path, "node_modules/pkg/x.py")
    with pytest.raises(target.NothingScanned):
        target.scan_target(argv=["--root", str(tmp_path)])


def test_the_command_line_chooses_the_patterns(tmp_path: Path):
    _tree(tmp_path, "a/one.py", "b/two.py")
    _, patterns = target.scan_target(argv=["--root", str(tmp_path), "--pattern", "b/*.py"])
    assert [p.name for p in target.matching_files(tmp_path, patterns)] == ["two.py"]


def test_no_tool_names_a_folder_layout_of_its_own():
    sources = [p for d in ("src", "scripts") for p in (_SUITE / d).rglob("*.py") if not p.name.endswith("_test.py")]
    assert len(sources) >= 20
    assert [p.name for p in sources if any(s in p.read_text(encoding="utf-8") for s in _STALE)] == []


@pytest.mark.parametrize("script", ["analyze_performance_simple.py", "analyze_architecture.py"])
def test_a_real_script_fails_when_there_is_nothing_to_read(tmp_path: Path, script: str):
    result = _run(script, tmp_path)
    assert result.returncode != 0
    assert "NothingScanned" in result.stderr


def test_the_real_architecture_script_reads_this_repository_layout(tmp_path: Path):
    (tmp_path / "autobot-backend").mkdir()
    (tmp_path / "autobot-backend" / "service.py").write_text(
        "class BillingService:\n    def charge(self, amount):\n        return amount\n", encoding="utf-8"
    )
    result = _run("analyze_architecture.py", tmp_path)
    assert result.returncode == 0, result.stderr
    report = json.loads((tmp_path / "architectural_analysis_report.json").read_text(encoding="utf-8"))
    assert report["total_components"] >= 1


def test_the_dashboard_refuses_an_empty_target(tmp_path: Path, monkeypatch):
    pytest.importorskip("sklearn")
    monkeypatch.syspath_prepend(str(_SUITE / "src"))  # its own imports are top-level names
    from code_quality_dashboard import CodeQualityDashboard

    with pytest.raises(target.NothingScanned):
        run_or_schedule(CodeQualityDashboard().generate_comprehensive_report(root_path=str(tmp_path)))


_CONCAT = 'def join(items):\n    out = ""\n    for item in items:\n        out += "x"\n    return out\n'


def test_the_simple_performance_script_reads_only_the_given_pattern(tmp_path: Path):
    _tree(tmp_path, "a/one.py", "b/two.py")
    result = _run("analyze_performance_simple.py", tmp_path, "--pattern", "b/*.py")
    assert result.returncode == 0, result.stderr
    report = json.loads((tmp_path / "performance_simple_analysis_report.json").read_text(encoding="utf-8"))
    assert report["files_analyzed"] == 1


@pytest.mark.parametrize("stem", ["performance_analyzer", "security_analyzer"])
def test_the_legacy_shims_keep_only_findings_in_the_given_pattern(tmp_path: Path, stem: str):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    for rel in ("a/one.py", "b/two.py"):
        (tmp_path / rel).write_text(_CONCAT + "\n\ndef run(text):\n    return eval(text)\n", encoding="utf-8")
    module = importlib.import_module(f"code_analysis.src.{stem}")
    cls = getattr(module, "Legacy" + stem.title().replace("_", ""))
    everything = cls._run_modern_analysis(None, str(tmp_path))
    narrowed = cls._run_modern_analysis(None, str(tmp_path), ["b/*.py"])
    assert {Path(f.file_path).name for f in everything} == {"one.py", "two.py"}
    assert {Path(f.file_path).name for f in narrowed} == {"two.py"}
