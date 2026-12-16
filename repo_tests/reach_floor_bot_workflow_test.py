# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The reach-floor re-pin bot never replaces a reviewed head, and its proof rows name what the run did (#22203, #22785).

``repin-reach-floors.yml`` follows the owner decision "freeze while open" that ``repin-size-ceilings.yml`` already
implements (``size_ceiling_bot_workflow_test.py``). Held here, each by contrast:

* with NO open bot PR it pushes the bot branch and opens a PR; with one open it does neither and edits no body,
  and only records what is new in one marker comment through the repo's one upsert action (#12984);
* the job runs from main only, so a dispatch from a branch cannot run an edited copy holding the token;
* a run whose measured commit is no longer main's tip opens no PR and posts no comment: the run queued for the
  newer main acts instead (#23280);
* the proof table has one row per PIN or UNPIN line of ``repin.log``; an UNPIN row argues ``computed_floor``.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml
from repo_tests._paths import repo_root

_WORKFLOW = repo_root() / ".github" / "workflows" / "repin-reach-floors.yml"
_RUNNER_SHELL = ["bash", "-e", "-c"]
_HEADER = "| AC | Precondition | Postcondition | Establishing lines | Argument | Reviewer |"


def _doc() -> dict:
    return yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))


def _step(name_part: str) -> dict:
    found = [s for s in _doc()["jobs"]["repin"]["steps"] if name_part in str(s.get("name", ""))]
    assert len(found) == 1, name_part
    return found[0]


def _evaluate(expr: str, *, changed: str, open_pr: str = "", fresh: str = "true", current: str = "true") -> bool:
    """Evaluate a step ``if:`` over one context; the only operands are these step outputs."""
    expr = " ".join(expr.split())
    expr = expr.replace("steps.tip.outputs.current", repr(current))
    expr = expr.replace("steps.repin.outputs.stale_left", repr("false"))
    expr = expr.replace("steps.lack.outputs.fresh", repr(fresh))
    expr = expr.replace("steps.repin.outputs.changed", repr(changed))
    expr = expr.replace("steps.find.outputs.open", repr(open_pr))
    return bool(eval(expr.replace("&&", " and "), {"__builtins__": {}}))  # noqa: S307 - this repo's own workflow text


def test_a_new_pr_needs_no_open_one_and_a_comment_needs_one() -> None:
    open_step = _step("Open the re-pin PR")["if"]
    lack_step = _step("Work out what the open PR lacks")["if"]
    note_step = _step("Record the new floors")["if"]
    assert _evaluate(open_step, changed="true", open_pr="") is True
    assert _evaluate(open_step, changed="true", open_pr="123") is False, "an open bot PR keeps its head (#22203)"
    assert _evaluate(open_step, changed="false", open_pr="") is False
    assert _evaluate(note_step, changed="true", open_pr="123") is True
    assert _evaluate(note_step, changed="true", open_pr="") is False
    assert _evaluate(note_step, changed="true", open_pr="123", fresh="false") is False, "nothing new, no comment"
    assert _evaluate(lack_step, changed="true", open_pr="123", fresh="") is True
    assert _evaluate(lack_step, changed="true", open_pr="") is False


def test_with_a_pr_open_there_is_no_push_no_create_and_no_body_edit_only_the_comment_upsert() -> None:
    text = _WORKFLOW.read_text(encoding="utf-8")
    pushes = [line.strip() for line in text.splitlines() if line.strip().startswith("git push")]
    assert len(pushes) == 1 and "git push" in _step("Open the re-pin PR")["run"]
    assert "retry_gh_pr_create" in _step("Open the re-pin PR")["run"]
    lack = _step("Work out what the open PR lacks")["run"]
    for forbidden in ("git push", "git checkout", "pr create", "retry_gh_pr_create", "pr edit", "--force"):
        assert forbidden not in lack, f"the freeze step must not use {forbidden!r}"
    assert "pr edit" not in text, "an open PR's body is never rewritten (#22203, #23241)"
    note = _step("Record the new floors")
    assert note["uses"] == "./.github/actions/upsert-pr-comment" and "run" not in note
    assert note["with"]["marker"] == "${{ env.LEFT_MARKER }}" and note["with"]["body-file"] == "comment.md"
    assert note["with"]["number"] == "${{ steps.find.outputs.open }}"
    assert 'gh pr list --head "$BRANCH" --state open' in _step("Find the open bot PR")["run"]


def test_the_two_markers_differ_so_the_comments_never_overwrite_each_other() -> None:
    left = _doc()["env"]["LEFT_MARKER"]
    assert left and left != _step("no longer needed")["env"]["MARKER"]


def test_the_job_runs_only_from_main() -> None:
    """A dispatch from a branch would run that branch's edited copy holding the token (#22203)."""
    assert _doc()["jobs"]["repin"]["if"] == "github.ref == 'refs/heads/main'"


_ACTING_STEPS = (
    "Find the open bot PR",
    "Open the re-pin PR",
    "Work out what the open PR lacks",
    "Record the new floors",
    "no longer needed",
)


def test_a_run_measured_on_a_superseded_main_opens_and_comments_nothing_23280() -> None:
    """Contrast pair per step: the same context acts when main is still the measured commit, and not once it moved."""
    contexts = {
        "Find the open bot PR": {"changed": "true"},
        "Open the re-pin PR": {"changed": "true", "open_pr": ""},
        "Work out what the open PR lacks": {"changed": "true", "open_pr": "123"},
        "Record the new floors": {"changed": "true", "open_pr": "123"},
        "no longer needed": {"changed": "false"},
    }
    for name in _ACTING_STEPS:
        expr = _step(name)["if"]
        assert _evaluate(expr, **contexts[name]) is True, name
        assert _evaluate(expr, **contexts[name], current="false") is False, f"{name} must stand down (#23280)"


def test_the_tip_check_runs_before_every_acting_step_and_compares_the_measured_sha_23280() -> None:
    steps = [str(s.get("name", "")) for s in _doc()["jobs"]["repin"]["steps"]]
    tip = _step("Stand down when main moved")
    first_acting = min(i for i, n in enumerate(steps) if any(part in n for part in _ACTING_STEPS))
    assert steps.index(tip["name"]) < first_acting
    assert tip["id"] == "tip" and tip["env"]["MEASURED"] == "${{ github.sha }}"
    assert "git/ref/heads/main" in tip["run"] and "current=false" in tip["run"] and "::notice::" in tip["run"]
    assert "pr " not in tip["run"] and "git push" not in tip["run"], "the check itself changes nothing"


def _proof_rows(tmp_path: Path, log: str) -> list[str]:
    """Run the open step's ``proof_rows`` function over *log*; return the rows it prints."""
    (tmp_path / "repin.log").write_text(log, encoding="utf-8")
    run = _step("Open the re-pin PR")["run"]
    start = run.index("proof_rows() {")
    end = run.index("ROWS=", start)
    script = run[start:end] + "\nproof_rows\n"
    done = subprocess.run([*_RUNNER_SHELL, script], cwd=tmp_path, env=dict(os.environ), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


_PIN = "PIN   a: floor -> 459 (population 479) in repo_tests/a_test.py:37"
_UNPIN = "UNPIN b: floor 300 -> computed from the base in repo_tests/b_test.py:12"


def test_the_proof_table_has_one_row_per_pin_or_unpin_line(tmp_path: Path) -> None:
    rows = _proof_rows(tmp_path, f"{_PIN}\nSKIP  c: reason\n{_UNPIN}\n")
    assert len(rows) == 2
    assert "repo_tests/a_test.py:37" in rows[0] and "population - skips - growth//2" in rows[0]
    assert "computed_floor" not in rows[0]
    assert "repo_tests/b_test.py:12" in rows[1]
    assert all(row.count("|") == 7 and row.endswith("| pending |") for row in rows), rows


def test_an_unpin_row_names_computed_floor_and_not_the_pin_formula(tmp_path: Path) -> None:
    (row,) = _proof_rows(tmp_path, f"{_UNPIN}\n")
    assert "computed_floor" in row and "population - skips - growth//2" not in row
    assert "Unpin the reach floor b" in row


def test_the_pr_body_keeps_the_six_column_header_and_covers_unpins() -> None:
    run = _step("Open the re-pin PR")["run"]
    assert _HEADER in run and "|---|---|---|---|---|---|" in run
    assert "computed_floor" in run and "an UNPIN" in run, "the Thinking Path covers a run that unpins"
    assert "Refs #22110" in run and "Closes" not in run
    assert '--milestone "$PR_MILESTONE" --label "$PR_PHASE_LABEL"' in run
