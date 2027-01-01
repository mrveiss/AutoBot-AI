# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Local pre-commit dispatches to the pre-commit framework (#16923).

``.pre-commit-config.yaml`` declares black/isort/flake8/autoflake/mypy and this
repo's own local guards, but nothing ran any of them locally: the ``pre-commit``
hook slot held only the Target Branch Guard, a self-contained script with no
pre-commit-framework dispatch at all. The first thing that ever ran black was
CI, one full round-trip after every formatting mistake.

Uses a hand-rolled local hook (``fake-formatter``) instead of the real
black/isort in the fixture's own ``.pre-commit-config.yaml`` — proving the
DISPATCH mechanism (this hook detects staged files and calls
``pre-commit run``, and a hook that modifies a file blocks the commit) does not
require network access to a real formatter's own pre-commit environment,
which a fresh CI runner is not guaranteed to have cached.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from autobot_shared.isolated_git import git, isolated_git_env, make_repo

_REPO_ROOT = repo_root()
_INSTALLER = _REPO_ROOT / "scripts" / "install-git-hooks.sh"
_TEMPLATE = _REPO_ROOT / "tools" / "git-hooks" / "pre-commit"

# requirements-ci/security.txt declares pre-commit==4.6.2, installed for
# every python-suite run -- but a dev environment or a future CI change
# could lack it. The hook itself skips gracefully (exits 0, does not block)
# when this is absent, which would make every positive test below pass
# vacuously (nothing corrected because nothing ran) rather than failing
# loudly. Skip explicitly instead, with a reason, matching MEASUREMENT_
# DISCIPLINE.md's nothing-found-vs-did-not-look distinction.
if shutil.which("pre-commit") is None:  # pragma: no cover - exercised only when absent
    pytest.skip(
        "'pre-commit' binary not on PATH -- cannot exercise the dispatch this module tests", allow_module_level=True
    )

_FIXTURE_CONFIG = """\
repos:
  - repo: local
    hooks:
      - id: fake-formatter
        name: fake formatter (test fixture)
        entry: python3 -c "import sys,pathlib; [p.write_text(p.read_text().replace('BADFORMAT', 'GOODFORMAT')) \
for p in map(pathlib.Path, sys.argv[1:])]"
        language: system
        files: \\.py$
        stages: [pre-commit]
      - id: file-recorder
        name: records the files it is given (test fixture)
        entry: python3 -c "import sys; open('seen-files', 'a').write(chr(10).join(sys.argv[1:]) + chr(10))"
        language: system
        files: \\.py$
        stages: [pre-commit]
      - id: always
        name: an always_run guard (test fixture)
        entry: python3 -c "import pathlib; pathlib.Path('always-ran').touch()"
        language: system
        pass_filenames: false
        always_run: true
        stages: [pre-commit]
"""


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    """#15246/#18940: isolated env -- an inherited GIT_DIR would point these calls at
    the real repository instead of the throwaway one under tmp_path."""
    return git(cwd, *args, check=check)


def _seed_repo(tmp_path: Path, *, name: str = "main") -> Path:
    """A throwaway repo carrying the real installer, the real pre-commit
    template, and a minimal, network-free .pre-commit-config.yaml."""
    repo = tmp_path / name
    (repo / "tools" / "git-hooks").mkdir(parents=True)
    (repo / "scripts").mkdir(parents=True)
    (repo / "tools" / "git-hooks" / "pre-commit").write_bytes(_TEMPLATE.read_bytes())
    (repo / "scripts" / "install-git-hooks.sh").write_bytes(_INSTALLER.read_bytes())
    (repo / ".pre-commit-config.yaml").write_text(_FIXTURE_CONFIG, encoding="utf-8")
    make_repo(repo, default_branch="main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", "seed")
    _git(repo, "checkout", "--quiet", "-b", "issue-1")
    return repo


def _install_from(cwd: Path) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["bash", str(cwd / "scripts" / "install-git-hooks.sh")], cwd=cwd, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


@pytest.fixture(name="seeded")
def _seeded(tmp_path: Path) -> Path:
    assert _INSTALLER.is_file(), f"{_INSTALLER} is missing — this guard has no subject"
    assert _TEMPLATE.is_file(), f"{_TEMPLATE} is missing"
    return _seed_repo(tmp_path)


# ---------------------------------------------------------------------------
# AC1 + AC3: an unformatted .py file is corrected locally, however it was
# created (here, via plain Path.write_text — never touched by an editor tool,
# the shape #16923 names as currently uncovered).
# ---------------------------------------------------------------------------


def test_a_badly_formatted_staged_file_is_corrected_and_the_commit_refused(seeded: Path) -> None:
    _install_from(seeded)
    (seeded / "bad.py").write_text("BADFORMAT = 1\n", encoding="utf-8")
    _git(seeded, "add", "bad.py")

    result = _git(seeded, "commit", "-m", "test", check=False)

    assert result.returncode != 0, "the commit should have been refused pending the formatter's fix"
    assert (seeded / "bad.py").read_text(
        encoding="utf-8"
    ) == "GOODFORMAT = 1\n", "the formatter dispatch did not correct the staged file — #16923 is not fixed"


def test_re_adding_the_corrected_file_lets_the_commit_through(seeded: Path) -> None:
    _install_from(seeded)
    (seeded / "bad.py").write_text("BADFORMAT = 1\n", encoding="utf-8")
    _git(seeded, "add", "bad.py")
    _git(seeded, "commit", "-m", "test", check=False)  # refused; file corrected on disk

    _git(seeded, "add", "bad.py")
    result = _git(seeded, "commit", "-m", "test", check=False)

    assert result.returncode == 0, result.stdout + result.stderr
    log = _git(seeded, "log", "--oneline", "-1").stdout
    assert "test" in log


def test_an_already_well_formatted_commit_is_not_blocked(seeded: Path) -> None:
    """No unnecessary friction: a file the fixture hook would not touch commits cleanly."""
    _install_from(seeded)
    (seeded / "good.py").write_text("GOODFORMAT = 1\n", encoding="utf-8")
    _git(seeded, "add", "good.py")

    result = _git(seeded, "commit", "-m", "test", check=False)
    assert result.returncode == 0, result.stdout + result.stderr


# ---------------------------------------------------------------------------
# AC2: the Target Branch Guard still fires, from the same commit attempt,
# BEFORE the formatter dispatch ever runs.
# ---------------------------------------------------------------------------


def test_the_target_branch_guard_still_blocks_protected_branches(seeded: Path) -> None:
    _install_from(seeded)
    _git(seeded, "checkout", "--quiet", "-b", "release")
    (seeded / "bad.py").write_text("BADFORMAT = 1\n", encoding="utf-8")
    _git(seeded, "add", "bad.py")

    result = _git(seeded, "commit", "-m", "test", check=False)

    assert result.returncode != 0
    assert "COMMIT BLOCKED" in result.stderr, result.stdout + result.stderr
    assert "release" in result.stderr
    assert (seeded / "bad.py").read_text(
        encoding="utf-8"
    ) == "BADFORMAT = 1\n", "the formatter dispatch ran even though the branch guard should have exited first"


def test_the_target_branch_guard_still_blocks_master(seeded: Path) -> None:
    _install_from(seeded)
    _git(seeded, "checkout", "--quiet", "-b", "master")
    result = _git(seeded, "commit", "--allow-empty", "-m", "test", check=False)
    assert result.returncode != 0
    assert "COMMIT BLOCKED" in result.stderr


# ---------------------------------------------------------------------------
# AC4: produced on a fresh clone (plain _seed_repo, above) AND a fresh worktree.
# ---------------------------------------------------------------------------


def test_the_dispatch_also_works_when_installed_from_a_worktree(seeded: Path, tmp_path: Path) -> None:
    worktree = tmp_path / "linked-wt"
    _git(seeded, "worktree", "add", "--quiet", "-b", "issue-2", str(worktree))

    _install_from(worktree)
    (worktree / "bad.py").write_text("BADFORMAT = 1\n", encoding="utf-8")
    _git(worktree, "add", "bad.py")
    result = _git(worktree, "commit", "-m", "test", check=False)

    assert result.returncode != 0
    assert (worktree / "bad.py").read_text(encoding="utf-8") == "GOODFORMAT = 1\n"


# ---------------------------------------------------------------------------
# AC5: negative control. The positive tests above must not be vacuous — this
# proves that against the PRE-#16923 hook (branch guard only, no dispatch),
# the same scenario stays uncorrected. If someone strips the dispatch back
# out of tools/git-hooks/pre-commit, this test starts failing.
# ---------------------------------------------------------------------------


def test_negative_control_the_pre_16923_hook_would_not_have_caught_this(tmp_path: Path) -> None:
    """Reconstructs the branch-guard-only hook (no formatter dispatch) and
    confirms the exact scenario test_a_badly_formatted_staged_file_is_corrected
    ... depends on would NOT have been caught by it -- so that test is not
    passing for an unrelated reason."""
    guard_only = _TEMPLATE.read_text(encoding="utf-8").split("# Formatter dispatch (#16923)")[0]
    guard_only = guard_only.replace(
        "        # Falls through to the formatter dispatch below (#16923) rather than\n"
        "        # exiting here -- the only change to this arm versus the sync source.\n",
        "        exit 0\n",
    )
    assert (
        "pre-commit run" not in guard_only
    ), "the split point did not remove the dispatch — this negative control would pass vacuously"

    repo = tmp_path / "pre16923"
    (repo / "tools" / "git-hooks").mkdir(parents=True)
    (repo / "scripts").mkdir(parents=True)
    (repo / "tools" / "git-hooks" / "pre-commit").write_text(guard_only, encoding="utf-8")
    (repo / "scripts" / "install-git-hooks.sh").write_bytes(_INSTALLER.read_bytes())
    (repo / ".pre-commit-config.yaml").write_text(_FIXTURE_CONFIG, encoding="utf-8")
    make_repo(repo, default_branch="main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", "seed")
    _git(repo, "checkout", "--quiet", "-b", "issue-1")

    _install_from(repo)
    (repo / "bad.py").write_text("BADFORMAT = 1\n", encoding="utf-8")
    _git(repo, "add", "bad.py")
    result = _git(repo, "commit", "-m", "test", check=False)

    assert result.returncode == 0, "the branch-guard-only hook should not have blocked this commit at all"
    assert (repo / "bad.py").read_text(encoding="utf-8") == "BADFORMAT = 1\n", (
        "the pre-#16923 hook corrected the file — the negative control's reconstruction is wrong, " "not the fix"
    )


# ---------------------------------------------------------------------------
# AC6: legitimate hook-less automation commits are unaffected. Named actor:
# github-actions[bot] via .github/workflows/auto-fix-generated-types.yml,
# which commits inside a fresh Actions checkout that never runs
# scripts/install-git-hooks.sh -- there is no hooks-dir entry to bypass.
# ---------------------------------------------------------------------------


def test_the_bot_commit_workflow_never_installs_local_hooks() -> None:
    # The caller and, since #18500, the composite action that holds its steps.
    workflows = [
        _REPO_ROOT / ".github" / "workflows" / "auto-fix-generated-types.yml",
        _REPO_ROOT / ".github" / "actions" / "generated-types-autofix" / "action.yml",
    ]
    for workflow in workflows:
        assert workflow.is_file(), f"{workflow} is missing — the named exemption's subject vanished"
    text = "\n".join(w.read_text(encoding="utf-8") for w in workflows)
    assert "Report drift with the command that fixes it" in text, "the autofix steps are not in the files read here"
    # #15362 removed this workflow's commit entirely: it reports the drift with the patch instead
    # of pushing a fix, and holds `contents: read`, so it CANNOT commit. AC6's exemption was
    # "this automation's commits are hook-less by construction"; "it makes no commits" satisfies
    # that more strongly, so the claim is asserted in its new form rather than deleted.
    assert "git commit" not in text, (
        "this workflow commits again -- #15362 made it report drift instead of pushing a fix. "
        "If a commit is deliberately reinstated, AC6's hook-less-by-construction claim has to be "
        "re-established, and `pull_request_workflows_cannot_push_15362_test.py` will fail too"
    )
    assert "install-git-hooks.sh" not in text, (
        "this workflow now installs local hooks -- if a commit is ever reinstated it would no "
        "longer be hook-less by construction, and the #16923 exemption claim would be stale"
    )


# ---------------------------------------------------------------------------
# #24335: finishing a merge checks only what differs from every parent.
# ---------------------------------------------------------------------------

_INCOMING = "incoming file.py"  # the space proves names survive the narrowing


def _commit_file(repo: Path, name: str, text: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "--quiet", "-m", f"add {name}")


def _conflicted_merge(repo: Path, resolution: str | None) -> None:
    """Merge a branch that adds a badly formatted file and conflicts on shared.py,
    then stage *resolution* (None deletes it). The hook is installed after the history is built."""
    _git(repo, "branch", "theirs")
    _commit_file(repo, "shared.py", "ours = 1\n")
    _git(repo, "checkout", "--quiet", "theirs")
    _commit_file(repo, _INCOMING, "BADFORMAT = 1\n")
    _commit_file(repo, "shared.py", "theirs = 1\n")
    _git(repo, "checkout", "--quiet", "-")
    assert _git(repo, "merge", "theirs", check=False).returncode != 0, "the fixture merge did not conflict"
    _install_from(repo)
    if resolution is None:
        _git(repo, "rm", "--quiet", "-f", "shared.py")
        return
    (repo / "shared.py").write_text(resolution, encoding="utf-8")
    _git(repo, "add", "shared.py")


def _read(repo: Path, name: str) -> str:
    return (repo / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("linked", [False, True], ids=["main-checkout", "linked-worktree"])
def test_a_file_taken_unchanged_from_the_other_side_does_not_block_a_merge(
    seeded: Path, tmp_path: Path, linked: bool
) -> None:
    repo = seeded
    if linked:
        repo = tmp_path / "merge-wt"
        _git(seeded, "worktree", "add", "--quiet", "-b", "issue-3", str(repo))
    _conflicted_merge(repo, "GOODFORMAT = 3\n")

    result = _git(repo, "commit", "-m", "test", check=False)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _read(repo, _INCOMING) == "BADFORMAT = 1\n"
    assert len(_git(repo, "rev-list", "--parents", "-1", "HEAD").stdout.split()) == 3


def test_a_badly_formatted_resolution_blocks_the_merge(seeded: Path) -> None:
    _conflicted_merge(seeded, "BADFORMAT = 3\n")

    result = _git(seeded, "commit", "-m", "test", check=False)

    assert result.returncode != 0
    assert _read(seeded, "shared.py") == "GOODFORMAT = 3\n"
    assert _read(seeded, _INCOMING) == "BADFORMAT = 1\n", "only the resolution is new work"


def test_an_octopus_merge_compares_against_every_merge_head(seeded: Path) -> None:
    for branch in ("side-a", "side-b"):
        _git(seeded, "checkout", "--quiet", "-b", branch, "issue-1")
        _commit_file(seeded, f"{branch}.py", "BADFORMAT = 1\n")
    _git(seeded, "checkout", "--quiet", "issue-1")
    _commit_file(seeded, "ours.py", "ours = 1\n")
    _git(seeded, "merge", "--no-commit", "side-a", "side-b")
    _install_from(seeded)

    result = _git(seeded, "commit", "-m", "test", check=False)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _read(seeded, "side-a.py") == _read(seeded, "side-b.py") == "BADFORMAT = 1\n"


def test_an_ordinary_commit_still_checks_every_staged_file(seeded: Path) -> None:
    _install_from(seeded)
    for name in ("first.py", "second file.py"):
        (seeded / name).write_text("BADFORMAT = 1\n", encoding="utf-8")
    _git(seeded, "add", "--", "first.py", "second file.py")

    result = _git(seeded, "commit", "-m", "test", check=False)

    assert result.returncode != 0
    assert _read(seeded, "first.py") == _read(seeded, "second file.py") == "GOODFORMAT = 1\n"


@pytest.mark.parametrize("resolution", ["ours = 1\n", None], ids=["one-side-taken", "only-a-deletion"])
def test_a_merge_with_no_file_to_pass_still_runs_the_always_run_hooks(seeded: Path, resolution: str | None) -> None:
    _conflicted_merge(seeded, resolution)

    result = _git(seeded, "commit", "-m", "test", check=False)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (seeded / "always-ran").is_file()
    assert not (seeded / "seen-files").exists(), "a file-filtered hook was given a file"


def test_a_commit_that_only_deletes_runs_the_always_run_hooks(seeded: Path) -> None:
    _commit_file(seeded, "doomed.py", "x = 1\n")
    _install_from(seeded)
    _git(seeded, "rm", "--quiet", "doomed.py")

    result = _git(seeded, "commit", "-m", "test", check=False)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (seeded / "always-ran").is_file()
    assert not (seeded / "seen-files").exists()


def test_a_commit_with_nothing_staged_runs_no_hook(seeded: Path) -> None:
    _install_from(seeded)

    result = _git(seeded, "commit", "--allow-empty", "-m", "test", check=False)

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (seeded / "always-ran").exists()


def test_a_failing_parent_diff_falls_back_to_every_staged_file(seeded: Path, tmp_path: Path) -> None:
    """The hook is run directly: git puts its own directory first on a hook's PATH,
    so a stand-in ``git`` is only picked up this way."""
    _conflicted_merge(seeded, "GOODFORMAT = 3\n")
    shim = tmp_path / "shim" / "git"
    shim.parent.mkdir()
    shim.write_text(
        '#!/bin/sh\ncase "$*" in *"--diff-filter=ACMRT "*) exit 128 ;; esac\n' f'exec "{shutil.which("git")}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    env = isolated_git_env()
    env["PATH"] = f"{shim.parent}{os.pathsep}{env['PATH']}"

    result = subprocess.run(["bash", str(_TEMPLATE)], cwd=seeded, env=env, capture_output=True, text=True)

    assert result.returncode != 0, result.stdout + result.stderr
    assert _read(seeded, _INCOMING) == "GOODFORMAT = 1\n"


# ---------------------------------------------------------------------------
# #13842 F4: format.sh must find the CI-parity interpreter
# ---------------------------------------------------------------------------


def test_format_sh_searches_the_parity_venv_before_falling_back() -> None:
    """The parity venv is 3.14 and deliberately NOT on PATH.

    `scripts/setup-ci-parity-env.sh` builds CI's exact interpreter at
    `$HOME/.venv-python-suite` and says so; it is intentionally kept off PATH
    so it cannot shadow the system python. The consequence F4 recorded is that
    `format.sh`'s `command -v` search could not see it, skipped a perfectly
    good 3.14 on the box, and fell through to whatever older interpreter had
    black -- which emits different output and makes a clean local run fail
    CI's format check.

    Asserted on the executable lines, not the whole file, so the comment
    explaining the search cannot satisfy this (#17941).
    """
    from tools.lint._comment_syntax import code_text

    script = (repo_root() / "scripts" / "format.sh").read_text(encoding="utf-8")
    code = code_text(script, name="format.sh")

    assert "venv-python-suite" in code, (
        "format.sh no longer looks for the CI-parity venv, so a box whose PATH python is "
        "older than 3.14 formats with the wrong interpreter even when 3.14 is installed (F4)"
    )
    assert "CI_PARITY_VENV" in code, (
        "the parity venv location is hardcoded; setup-ci-parity-env.sh honours CI_PARITY_VENV "
        "and format.sh must agree or the two disagree about where the interpreter is"
    )

    parity_at = code.index("venv-python-suite")
    fallback_at = code.index("python3.13")
    assert parity_at < fallback_at, (
        "format.sh checks the fallback chain before the parity venv, so an older interpreter "
        "with black installed still wins -- which is the drift F4 describes"
    )
