# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The post-merge bot that lowers the file-size ceilings never replaces a reviewed head (#22748, #22203).

``repin-size-ceilings.yml`` runs each size gate's own ``--repin-ceilings`` on main and opens ONE pull
request. Held here, each by contrast:

* it rewrites exactly the ceiling tables the three gates read, no more (derived from the gates, not typed);
* with NO open bot PR it pushes the bot branch and opens a PR; with one open it does neither, and only
  records what is new in one marker comment, upserted through the repo's one action (#12984; the flaw
  #22203 records in the other re-pin bots);
* it never closes a PR, never pushes main, and never runs on a pull request.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from repo_tests._paths import repo_root

_WORKFLOW = repo_root() / ".github" / "workflows" / "repin-size-ceilings.yml"
_GATES = ("check_python_file_size", "check_frontend_file_size", "check_shell_file_size")
_RUNNER_SHELL = ["bash", "-e", "-c"]


def _doc() -> dict:
    return yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))


def _steps() -> list[dict]:
    return _doc()["jobs"]["lower"]["steps"]


def _step(name_part: str) -> dict:
    found = [s for s in _steps() if name_part in str(s.get("name", ""))]
    assert len(found) == 1, name_part
    return found[0]


def _gate_table(gate: str) -> str:
    path = repo_root() / "scripts" / f"{gate}.py"
    spec = importlib.util.spec_from_file_location(f"_bot_{gate}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(Path(module.KNOWN_LARGE_FILE).resolve().relative_to(repo_root().resolve()))


def _evaluate(expr: str, *, changed: str, open_pr: str, fresh: str = "true") -> bool:
    """Evaluate a step ``if:`` over one context; the only operands are the three step outputs."""
    expr = " ".join(expr.split())
    expr = expr.replace("steps.lack.outputs.fresh", repr(fresh))
    expr = expr.replace("steps.repin.outputs.changed", repr(changed))
    expr = expr.replace("steps.find.outputs.open", repr(open_pr))
    return bool(eval(expr.replace("&&", " and "), {"__builtins__": {}}))  # noqa: S307 - this repo's own workflow text


def test_the_workflow_runs_daily_on_main_only_and_never_on_a_pull_request() -> None:
    triggers = _doc()[True]  # YAML parses the bare key `on` as the boolean True
    assert "push" not in triggers, "a daily schedule carries it: a stale ceiling is harmless (#22910)"
    assert triggers["schedule"] == [{"cron": "40 4 * * *"}]
    assert "workflow_dispatch" in triggers and "pull_request" not in triggers


def test_it_rewrites_exactly_the_tables_the_gates_read() -> None:
    """Derived from the gates: a table that moves home is a table the bot would silently stop lowering."""
    declared = set(_doc()["env"]["TABLES"].split())
    assert declared == {_gate_table(gate) for gate in _GATES}
    run = _step("Lower every ceiling")["run"]
    for gate in _GATES:
        assert gate in run
    assert "--repin-ceilings" in run


def test_it_runs_the_gates_own_lowering_and_adds_no_second_mechanism() -> None:
    """The lowering is ``--repin-ceilings`` (FileSizeGuard.repin_ceilings); the bot has no rewriter of its own."""
    text = _WORKFLOW.read_text(encoding="utf-8")
    assert "sed -i" not in text and "python3 -c" not in text
    assert "<<'EOF'" not in text and "<<EOF" not in text


def test_a_new_pr_needs_no_open_one_and_a_comment_needs_one() -> None:
    open_step = _step("Open the ceiling PR")["if"]
    lack_step = _step("Work out what the open PR lacks")["if"]
    note_step = _step("Record the new ceilings")["if"]
    assert _evaluate(open_step, changed="true", open_pr="") is True
    assert _evaluate(open_step, changed="true", open_pr="123") is False, "an open bot PR must keep its head (#22203)"
    assert _evaluate(open_step, changed="false", open_pr="") is False
    assert _evaluate(note_step, changed="true", open_pr="123") is True
    assert _evaluate(note_step, changed="true", open_pr="") is False
    assert _evaluate(note_step, changed="false", open_pr="123") is False
    assert _evaluate(note_step, changed="true", open_pr="123", fresh="false") is False, "nothing new, no comment"
    assert _evaluate(lack_step, changed="true", open_pr="123", fresh="") is True
    assert _evaluate(lack_step, changed="true", open_pr="") is False


def test_only_the_open_step_pushes_and_only_the_bot_branch() -> None:
    text = _WORKFLOW.read_text(encoding="utf-8")
    pushes = [line.strip() for line in text.splitlines() if line.strip().startswith("git push")]
    assert len(pushes) == 1 and pushes[0].split()[-1] == '"$BRANCH"'
    assert "main" not in pushes[0].split()
    assert _doc()["env"]["BRANCH"] not in ("main", "release")
    assert "git push" in _step("Open the ceiling PR")["run"]
    note = _step("Work out what the open PR lacks")["run"]
    for forbidden in ("git push", "git checkout", "gh pr create", "--force"):
        assert forbidden not in note, f"the freeze step must not use {forbidden!r}"
    assert "run" not in _step("Record the new ceilings"), "the comment goes through the one upsert action"
    assert "gh pr comment" not in text and "gh api" not in text, "no hand-rolled find-and-update (#12984)"
    assert "gh pr close" not in text, "no PR is closed without a merge"
    assert 'gh pr list --head "$BRANCH" --state open' in _step("Find the open bot PR")["run"]


def test_the_bot_pr_carries_the_issues_milestone_labels_and_a_proof_table() -> None:
    env, run = _doc()["env"], _step("Open the ceiling PR")["run"]
    assert env["PR_MILESTONE"].startswith("M4 ")
    assert env["PR_LABELS"].split(",") == ["ci", "tech-debt", "area: ci-gates", "phase:M4.9"]
    assert '--milestone "$PR_MILESTONE"' in run
    assert "| AC | Precondition | Postcondition | Establishing lines | Argument | Reviewer |" in run
    assert "| pending |" in run
    for heading in ("Thinking Path", "What Changed", "Verification", "Model Used"):
        assert f"## {heading}" in run
    assert "Refs #22748" in run and "Closes" not in run


def test_the_comment_step_is_the_one_upsert_action_with_the_marker_and_body_the_bot_writes() -> None:
    step = _step("Record the new ceilings")
    assert step["uses"] == "./.github/actions/upsert-pr-comment"
    assert step["with"]["marker"] == "${{ env.MARKER }}" and _doc()["env"]["MARKER"]
    assert step["with"]["number"] == "${{ steps.find.outputs.open }}"
    assert step["with"]["body-file"] == "comment.md" and "comment.md" in _step("Work out what")["run"]


def _fake_gh(bin_dir: Path, body: str) -> Path:
    """A ``gh`` stub: ``pr view`` prints *body*, every call is logged."""
    log = bin_dir / "gh.log"
    script = bin_dir / "gh"
    script.write_text(
        f'#!/bin/sh\necho "$*" >> "{log}"\n' f'case "$1 $2" in "pr view") cat "{bin_dir}/body.txt" ;; esac\nexit 0\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    (bin_dir / "body.txt").write_text(body, encoding="utf-8")
    return log


def _run_note(tmp_path: Path, pr_body: str, lowered: str) -> tuple[list[str], str]:
    """Run the comparison step; return the ``gh`` calls it made and what it wrote to ``GITHUB_OUTPUT``."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = _fake_gh(bin_dir, pr_body)
    (tmp_path / "lowered.log").write_text(lowered, encoding="utf-8")
    out = tmp_path / "out.txt"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "OPEN": "7",
        "MARKER": "<!-- m -->",
        "GITHUB_OUTPUT": str(out),
    }
    done = subprocess.run(
        [*_RUNNER_SHELL, _step("Work out what the open PR lacks")["run"]],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return calls, out.read_text(encoding="utf-8")


LOWERED = '-    "a/big.py": 900,\n+    "a/big.py": 800,\n'


def test_an_open_pr_that_already_carries_every_change_gets_no_comment(tmp_path: Path) -> None:
    calls, outputs = _run_note(tmp_path, "## What Changed\n\n```\n" + LOWERED + "```\n", LOWERED)
    assert "fresh=false" in outputs and not (tmp_path / "comment.md").exists()
    assert not any("comment" in c for c in calls), calls


def test_a_change_the_open_pr_lacks_is_written_to_one_comment_body_and_nothing_is_pushed(tmp_path: Path) -> None:
    """The contrast: same open PR, one extra entry line, and exactly one comment body (for the upsert) appears."""
    carried = "## What Changed\n\n```\n" + LOWERED + "```\n"
    calls, outputs = _run_note(tmp_path, carried, LOWERED + '-    "b.py": 700,\n')
    assert "fresh=true" in outputs, outputs
    body = (tmp_path / "comment.md").read_text(encoding="utf-8")
    assert body.startswith("<!-- m -->") and body.count("b.py") == 1
    assert "a/big.py" not in (tmp_path / "fresh.log").read_text(encoding="utf-8")
    assert not any(c.startswith(("pr comment", "api")) for c in calls), calls


@pytest.mark.parametrize("body", ["", "\n\n"])
def test_a_blank_pr_body_does_not_hide_a_new_entry(tmp_path: Path, body: str) -> None:
    """An empty pattern line must not match everything and swallow the change (``grep -x`` keeps it inert)."""
    _, outputs = _run_note(tmp_path, body, LOWERED)
    assert "fresh=true" in outputs, outputs


def test_the_job_runs_only_from_main() -> None:
    """A dispatch from a branch would run that branch's edited copy holding the token (#22748)."""
    assert _doc()["jobs"]["lower"]["if"] == "github.ref == 'refs/heads/main'"


def test_the_dispatch_and_the_job_permissions_are_what_the_bot_needs() -> None:
    """A manual dispatch is allowed (the `if` above pins it to main); the job writes only contents and PRs (#22910)."""
    assert "workflow_dispatch" in _doc()[True]
    (job,) = _doc()["jobs"].values()
    assert job["permissions"] == {"contents": "write", "pull-requests": "write"}
    assert _doc()["permissions"] == {"contents": "read"}
