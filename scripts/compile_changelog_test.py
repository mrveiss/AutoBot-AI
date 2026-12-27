# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The changelog compiler loses no fragment (#23992) and links no placeholder or wrong pull request (#16588)."""

from __future__ import annotations

import subprocess  # nosec B404  # only the exception type
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import compile_changelog  # noqa: E402

from autobot_shared.isolated_git import git  # noqa: E402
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
    monkeypatch.setattr(compile_changelog, "REPO_ROOT", tmp_path)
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


def test_a_quoted_type_is_read_as_yaml(tree):
    for name, line in (
        ("1-value.md", 'type: "fix"'),
        ("2-key.md", '"type": security'),
        ("3-note.md", "type: docs # why"),
    ):
        (tree / name).write_text(f"---\n{line}\nissue: 0012\n---\nText.\n", encoding="utf-8")
    fragments = compile_changelog.load_fragments(tree)
    assert [f["type"] for f in fragments] == ["fix", "security", "docs"]
    assert {f["issue"] for f in fragments} == {"0012"}, "a number stays as written"


@pytest.mark.parametrize(
    ("frontmatter", "reason"),
    [
        ('"type": fixed', "unknown type 'fixed'"),
        ("scope: backend", "no type"),
        ("type:", "no type"),
        ("type: [fix, docs]", "'type' must be a single value"),
        ("type: fix\nissue: [1, 2]", "'issue' must be a single value"),
        ("type: fix: docs", "frontmatter is not valid YAML"),
        ("- fix", "frontmatter has no 'key: value' lines"),
    ],
)
def test_a_field_that_cannot_be_read_is_refused_with_its_reason(tree, monkeypatch, frontmatter, reason):
    (tree / "6-odd.md").write_text(f"---\n{frontmatter}\n---\nText.\n", encoding="utf-8")
    with pytest.raises(SystemExit) as stopped:
        _run(monkeypatch, "--check")
    assert f"6-odd.md: {reason}" in str(stopped.value.code)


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


def _land(repo: Path, name: str, branch: str, merge_subject: str, pr: str = "0") -> None:
    """Add fragment *name* on *branch* with an issue-number suffix in its commit, then merge it into main."""
    git(repo, "checkout", "-q", "-b", branch, "main")
    _write(repo / "changelog" / "unreleased", name, "fix", body=f"Entry {name}.", extra=f"pr: {pr}\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "fix(install): a change (#18666)")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", merge_subject, branch)


@pytest.fixture
def landed(tree) -> Path:
    """A repository whose ``origin/main`` received four fragments in four ways, compiled from ``release``."""
    repo = tree.parents[1]
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "chore: start")
    _land(repo, "1-single.md", "issue-1-a", "Merge pull request #501 from mrveiss/issue-1-a")
    _land(repo, "2-train.md", "train-7", "Merge pull request #502 from mrveiss/train-7", pr="0000")
    _land(repo, "3-typed.md", "issue-3-c", "Merge pull request #503 from mrveiss/issue-3-c", pr="77")
    _write(tree, "4-squash.md", "fix", body="Entry 4-squash.md.")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "fix(install): squashed (#18667)")
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    git(repo, "checkout", "-q", "-b", "release", "main~4")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge pull request #900 from mrveiss/main", "main")
    return repo


def _note(notes: str, name: str) -> str:
    return next(line for line in notes.splitlines() if f"Entry {name}." in line)


def test_a_placeholder_pr_becomes_the_pull_request_that_landed_the_fragment(landed):
    notes = compile_changelog.compile_fragments("v9.9.9", None)
    assert "/pull/501)" in _note(notes, "1-single.md")
    assert "/pull/77)" in _note(notes, "3-typed.md"), "a real number in the fragment is kept"
    for name in ("2-train.md", "4-squash.md"):
        assert "/pull/" not in _note(notes, name), "no link rather than a wrong one"
    assert "18666" not in notes and "18667" not in notes, "an issue-number suffix is never a pull request"
    assert "/pull/900" not in notes, "a promotion to release is not where a fragment landed"


def test_without_a_landing_branch_the_notes_compile_without_pull_links(tree, capsys):
    git(tree.parents[1], "init", "-q")
    _write(tree, "1-alone.md", "fix", body="Entry 1-alone.md.", extra="pr: 0\n")
    notes = compile_changelog.compile_fragments("v9.9.9", None)
    assert "/issues/12)" in _note(notes, "1-alone.md")
    assert "/pull/" not in notes
    assert "no PR links derived" in capsys.readouterr().err


def test_a_shallow_checkout_links_no_pull_request_instead_of_its_oldest_merge(landed, capsys):
    boundary = git(landed, "rev-parse", "main~1").stdout  # the merge of #503; history before it is cut off
    (landed / ".git" / "shallow").write_text(boundary, encoding="utf-8")
    notes = compile_changelog.compile_fragments("v9.9.9", None)
    assert "/pull/" not in _note(notes, "1-single.md"), "#503 did not land this fragment"
    assert "the checkout is shallow" in capsys.readouterr().err


@pytest.mark.parametrize("slow", ["rev-parse", "log"])
def test_a_git_query_that_takes_too_long_costs_the_links_not_the_notes(landed, monkeypatch, capsys, slow):
    real = compile_changelog.run_git

    def _git(argv, **options):
        if argv[0] == slow:
            raise subprocess.TimeoutExpired(cmd=["git", *argv], timeout=30)
        return real(argv, **options)

    monkeypatch.setattr(compile_changelog, "run_git", _git)
    _run(monkeypatch, "--version", "v9.9.9")
    notes = (landed / "changelog" / "v9.9.9.md").read_text(encoding="utf-8")
    assert "Entry 1-single.md." in notes and "/pull/501)" not in notes
    assert "/pull/77)" in _note(notes, "3-typed.md"), "a number written in the fragment needs no git"
    assert "git took longer than 30 seconds" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["", "0", "00", "0000", "TBD"])
def test_a_placeholder_number_is_never_a_link(value):
    line = compile_changelog.fragment_line({"scope": "", "body": "Text.", "issue": value, "pr": value})
    assert line == "- Text."


def test_real_numbers_are_linked():
    line = compile_changelog.fragment_line({"scope": "", "body": "Text.", "issue": "10", "pr": "200"})
    assert "/issues/10)" in line and "/pull/200)" in line
