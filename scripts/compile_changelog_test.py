# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The changelog compiler loses no fragment (#23992)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import compile_changelog  # noqa: E402

from autobot_shared.paths import project_root  # noqa: E402


def _write(directory: Path, name: str, kind: str, body: str = "What changed.", extra: str = "") -> Path:
    path = directory / name
    path.write_text(f"---\ntype: {kind}\nscope: backend\nissue: 12\n{extra}---\n{body}\n", encoding="utf-8")
    return path


@pytest.fixture
def tree(tmp_path, monkeypatch) -> Path:
    """A stand-in ``changelog/``; the fixture's value is its ``unreleased`` directory."""
    unreleased = tmp_path / "changelog" / "unreleased"
    unreleased.mkdir(parents=True)
    (unreleased / "TEMPLATE.md").write_text("no frontmatter here\n", encoding="utf-8")
    monkeypatch.setattr(compile_changelog, "CHANGELOG_DIR", unreleased.parent)
    monkeypatch.setattr(compile_changelog, "UNRELEASED_DIR", unreleased)
    return unreleased


def _run(monkeypatch, *argv: str) -> None:
    monkeypatch.setattr(sys, "argv", ["compile_changelog.py", *argv])
    compile_changelog.main()


def test_an_unknown_type_is_refused_by_file_name_and_nothing_is_written(tree, monkeypatch):
    _write(tree, "1-good.md", "fix")
    _write(tree, "2-slip.md", "fixed")
    with pytest.raises(SystemExit) as stopped:
        _run(monkeypatch, "--version", "v9.9.9")
    message = str(stopped.value.code)
    assert "2-slip.md: unknown type 'fixed'" in message
    assert "feat, fix, security" in message
    assert "1-good.md" not in message
    assert not (tree.parent / "v9.9.9.md").exists()
    assert (tree / "1-good.md").exists(), "a refused run archives nothing"


def test_a_fragment_without_frontmatter_is_refused_too(tree):
    (tree / "3-bare.md").write_text("Only a sentence.\n", encoding="utf-8")
    _write(tree, "4-slip.md", "feature")
    with pytest.raises(compile_changelog.FragmentError) as refused:
        compile_changelog.load_fragments(tree)
    assert "3-bare.md: no frontmatter" in str(refused.value)
    assert "4-slip.md: unknown type 'feature'" in str(refused.value), "every bad file is named in one run"


def test_check_fails_on_a_bad_fragment_and_writes_nothing_on_a_good_one(tree, monkeypatch, capsys):
    good = _write(tree, "1-good.md", "fix")
    _run(monkeypatch, "--check")
    assert "1 changelog fragment(s)" in capsys.readouterr().out
    assert good.exists()
    assert sorted(p.name for p in tree.parent.iterdir()) == ["unreleased"]
    _write(tree, "2-slip.md", "fixed")
    with pytest.raises(SystemExit) as stopped:
        _run(monkeypatch, "--check")
    assert stopped.value.code, "a non-empty exit message is exit status 1"


@pytest.mark.parametrize("kind", compile_changelog.TYPE_ORDER)
def test_every_allowed_type_reaches_the_release_notes(tree, monkeypatch, kind):
    _write(tree, "5-entry.md", kind, body=f"A {kind} entry.")
    _run(monkeypatch, "--version", "9.9.9")
    notes = (tree.parent / "v9.9.9.md").read_text(encoding="utf-8")
    assert f"#### {compile_changelog.TYPE_LABELS[kind]}" in notes
    assert f"A {kind} entry." in notes
    assert (tree.parent / "v9.9.9" / "fragments" / "5-entry.md").exists()
    assert [p.name for p in tree.iterdir()] == ["TEMPLATE.md"]


def test_the_always_run_pull_request_gate_checks_the_fragments():
    """The gate job itself carries no condition, and neither may the step: a changelog-only diff must reach it."""
    gate = project_root() / ".github" / "workflows" / "_gate-precommit.yml"
    job = yaml.safe_load(gate.read_text(encoding="utf-8"))["jobs"]["precommit-config"]
    steps = [s for s in job["steps"] if s.get("run", "").strip() == "python3 scripts/compile_changelog.py --check"]
    assert len(steps) == 1
    assert "if" not in steps[0] and "continue-on-error" not in steps[0]
    assert "if" not in job
