# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The runaway PR-queue detector must warn, and must never fail a check.

#14718: `check-pr-limit` in `.github/workflows/pr-queue-gate.yml` calls itself
a warn-only runaway detector — its own notice text ends "It never blocks a
merge." It built the open-PR list by passing `--argjson` to `gh pr list`, which
has no such flag, so `gh` errored and `set -e` killed the step. The check went
red every time the threshold was crossed, and the notice was never posted once:
the step died before reaching `gh pr comment`.

Two properties are covered here, both by execution rather than by reading the
YAML:

* the list builder produces the right list, and rejects input it cannot trust;
* the workflow's own `run` block exits 0 even when `gh` fails underneath it,
  because a detector whose failure can redden a required check is worse than
  no detector.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO_ROOT / "pipeline-scripts" / "pr-queue-open-list.sh"
_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "pr-queue-gate.yml"

# Enough open PRs to put the stubbed repo past the workflow's threshold, so the
# tests exercise the runaway branch rather than the quiet one.
_OPEN_PRS = [{"number": 100 + i, "title": f"pr number {100 + i}"} for i in range(30)]


def _gh_stub_script(count_rc: int, list_rc: int, comment_rc: int, total: str | None) -> str:
    """The bash body of the fake `gh` (see `_write_gh_stub`)."""
    payload = "".join(f'{{"number": {p["number"]}, "title": "{p["title"]}"}},' for p in _OPEN_PRS).rstrip(",")
    return (
        "#!/bin/bash\n"
        # Real `gh pr list` has no --argjson; it takes the next token as the
        # value of --jq and then rejects the leftovers. Emulating that is what
        # makes this stub able to reproduce #14718 at all.
        'for a in "$@"; do [ "$a" = "--argjson" ] && {\n'
        '  echo "unknown arguments; please quote all values that have spaces" >&2\n'
        "  exit 1; }; done\n"
        'for a in "$@"; do [ "$a" = "comment" ] && exit %d; done\n'
        # `gh api` identifies the count call (search total) and nothing else.
        'for a in "$@"; do [ "$a" = "api" ] && {\n'
        "  if [ %d -ne 0 ]; then echo 'stub: gh count failed' >&2; exit %d; fi\n"
        "  echo %s; exit 0; }; done\n"
        "if [ %d -ne 0 ]; then echo 'stub: gh list failed' >&2; exit %d; fi\n"
        "echo '[%s]'\n"
        % (comment_rc, count_rc, count_rc, total if total is not None else len(_OPEN_PRS), list_rc, list_rc, payload)
    )


def _write_gh_stub(
    directory: Path, *, count_rc: int = 0, list_rc: int = 0, comment_rc: int = 0, total: str | None = None
) -> None:
    """Put a fake `gh` on PATH that mimics the three calls the gate makes.

    The gate calls `gh pr list` TWICE and they must be controllable
    separately. The first is the `gh api` search total, the exact count; the second
    (inside `pr-queue-open-list.sh`) fetches the list itself and only happens
    on the runaway branch. A single failure switch for both made the count
    fail first, which sent the gate down the quiet path — so the case meant to
    exercise the list fallback never reached it, and passed for the wrong
    reason.
    """
    stub = directory / "gh"
    stub.write_text(_gh_stub_script(count_rc, list_rc, comment_rc, total), encoding="utf-8")
    stub.chmod(0o755)


def _env_with_stub(directory: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = f"{directory}{os.pathsep}{env['PATH']}"
    env["REPO"] = "owner/repo"
    env["PR_NUMBER"] = "105"
    env["GH_TOKEN"] = "stub-token-not-a-real-credential"
    return env


def test_the_script_is_where_the_workflow_calls_it() -> None:
    """A missing script would make every assertion below vacuous."""
    assert _SCRIPT.is_file(), f"{_SCRIPT} is missing"
    assert _WORKFLOW.is_file(), f"{_WORKFLOW} is missing"


def test_open_list_excludes_the_current_pr(tmp_path: Path) -> None:
    """The whole point of the `$skip` binding that #14718 broke."""
    _write_gh_stub(tmp_path)
    result = subprocess.run(
        ["bash", str(_SCRIPT), "owner/repo", "105"],
        capture_output=True,
        text=True,
        env=_env_with_stub(tmp_path),
        cwd=_REPO_ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "- #105 " not in result.stdout, "the current PR must not list itself"
    assert "- #104 pr number 104" in result.stdout
    assert result.stdout.count("- #") == len(_OPEN_PRS) - 1


def test_a_non_numeric_pr_number_is_rejected(tmp_path: Path) -> None:
    """`--argjson` needs a number; a string would silently match nothing."""
    _write_gh_stub(tmp_path)
    result = subprocess.run(
        ["bash", str(_SCRIPT), "owner/repo", "not-a-number"],
        capture_output=True,
        text=True,
        env=_env_with_stub(tmp_path),
        cwd=_REPO_ROOT,
        check=False,
    )
    assert result.returncode != 0
    assert "must be numeric" in result.stderr


def test_the_script_reports_a_gh_failure_rather_than_hiding_it(tmp_path: Path) -> None:
    """The script is honest; making it non-fatal is the caller's job."""
    _write_gh_stub(tmp_path, list_rc=1)
    result = subprocess.run(
        ["bash", str(_SCRIPT), "owner/repo", "105"],
        capture_output=True,
        text=True,
        env=_env_with_stub(tmp_path),
        cwd=_REPO_ROOT,
        check=False,
    )
    assert result.returncode != 0, "a gh failure must not be swallowed here"


def _run_list_script(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(_SCRIPT), "owner/repo", "105"],
        capture_output=True,
        text=True,
        env=_env_with_stub(tmp_path),
        cwd=_REPO_ROOT,
        check=False,
    )


def test_a_truncated_list_says_so(tmp_path: Path) -> None:
    """#22625: when the search total exceeds the listed rows, the list says it is short."""
    _write_gh_stub(tmp_path, total=str(len(_OPEN_PRS) + 7))
    result = _run_list_script(tmp_path)
    assert result.returncode == 0, result.stderr
    assert f"list truncated: showing {len(_OPEN_PRS)} of {len(_OPEN_PRS) + 7}" in result.stdout


def test_a_non_numeric_total_adds_no_truncation_line(tmp_path: Path) -> None:
    """A `null` total (API oddity) must neither crash the script nor invent a warning."""
    _write_gh_stub(tmp_path, total="null")
    result = _run_list_script(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "list truncated" not in result.stdout


def test_a_failed_count_is_noted_on_stderr_only(tmp_path: Path) -> None:
    """The count is warn-only: exit 0, stdout unchanged, one note on stderr."""
    _write_gh_stub(tmp_path, count_rc=1)
    result = _run_list_script(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "list truncated" not in result.stdout
    assert "truncation check skipped" in result.stderr


def _gate_run_block() -> str:
    """The `run:` script the workflow actually executes."""
    workflow = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["check-pr-limit"]["steps"]
    blocks = [step["run"] for step in steps if "run" in step]
    assert len(blocks) == 1, f"expected one run block, found {len(blocks)}"
    return blocks[0]


@pytest.mark.parametrize(
    ("label", "kwargs", "reaches_runaway"),
    [
        ("everything works", {}, True),
        ("posting the notice fails", {"comment_rc": 1}, True),
        ("listing the PRs fails", {"list_rc": 1}, True),
        ("counting the PRs fails", {"count_rc": 1}, False),
    ],
)
def test_the_gate_never_fails_the_check(
    tmp_path: Path, label: str, kwargs: dict[str, int], reaches_runaway: bool
) -> None:
    """Warn-only, enforced by running it — this is the #14718 regression.

    `reaches_runaway` is asserted, not assumed. Without it a case can fail its
    way onto the quiet path and pass for the wrong reason: when a single switch
    failed both `gh pr list` calls, the count died first, the gate skipped the
    runaway branch entirely, and the case nominally covering the open-list
    fallback exercised none of it. Deleting that fallback left the suite green.
    """
    _write_gh_stub(tmp_path, **kwargs)
    script = tmp_path / "gate.sh"
    script.write_text(_gate_run_block(), encoding="utf-8")
    result = subprocess.run(
        # Actions runs a `run:` block as `bash --noprofile --norc -eo pipefail`.
        # Plain `bash` would let a failed command slide and under-reproduce the
        # very failure this test exists for.
        ["bash", "-eo", "pipefail", str(script)],
        capture_output=True,
        text=True,
        env=_env_with_stub(tmp_path),
        cwd=_REPO_ROOT,
        check=False,
    )
    assert result.returncode == 0, (
        f"the runaway gate exited {result.returncode} when {label}. It is "
        f"documented warn-only and must never fail a check.\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    reached = "Runaway threshold reached" in result.stdout
    assert reached is reaches_runaway, (
        f"when {label} the gate {'reached' if reached else 'did not reach'} the "
        f"runaway branch, expected the opposite. A case that silently takes the "
        f"quiet path proves nothing about the branch it is meant to cover.\n"
        f"stdout:\n{result.stdout}"
    )


def test_the_stub_stays_above_the_workflow_threshold() -> None:
    """Tie the stub's size to the gate's own threshold, not to a guess.

    The parametrised cases above already assert which branch each one took, so
    a stub that silently stopped tripping the runaway branch would be caught —
    but caught as three confusing failures that all look like the gate broke.

    The real hazard is drift in one direction: raise ``RUNAWAY_THRESHOLD`` in
    the workflow and the stub's PR count quietly stops exceeding it. Reading
    the threshold out of the workflow and comparing it here turns that into one
    failure that names the actual cause.
    """
    match = re.search(r"RUNAWAY_THRESHOLD=(\d+)", _gate_run_block())
    assert match, (
        "could not find RUNAWAY_THRESHOLD in the gate's run block — if it was "
        "renamed, repoint this test rather than dropping the check"
    )
    threshold = int(match.group(1))

    assert len(_OPEN_PRS) > threshold, (
        f"the stub builds {len(_OPEN_PRS)} open PRs but the gate's threshold is "
        f"{threshold}. The runaway branch can no longer be reached, so every "
        f"case that expects it would fail for a reason that looks like the gate "
        f"is broken. Raise the stub above the threshold."
    )


def test_every_step_outside_the_run_block_tolerates_failure() -> None:
    """Steps around the `run:` block must not be able to redden the check.

    The tests above execute the `run:` block and prove it swallows its own
    failures. They cannot reach the other steps in the job, and a job fails if
    *any* step fails — so a checkout blip would reproduce the exact "warn-only
    job goes red" failure this gate was fixed for, from a step no execution
    test touches. Structure is the only place left to assert it.
    """
    workflow = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"]["check-pr-limit"]

    unguarded = [
        step.get("name") or step.get("uses")
        for step in job["steps"]
        if "run" not in step and step.get("continue-on-error") is not True
    ]
    assert not unguarded, (
        f"these steps can fail the warn-only gate: {unguarded}. Give each "
        f"`continue-on-error: true`, or move its work into the run block where "
        f"the tests above can prove it degrades instead of failing."
    )


def test_the_job_declares_the_scopes_its_steps_need() -> None:
    """Naming any permission sets every unnamed scope to `none`."""
    workflow = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"]["check-pr-limit"]
    permissions = job.get("permissions", {})

    if any("uses" in step and "checkout" in step["uses"] for step in job["steps"]):
        assert permissions.get("contents") == "read", (
            "the job checks out the repository but does not declare "
            "`contents: read`; declaring any permission drops every unlisted "
            "scope to `none`"
        )
    assert (
        permissions.get("pull-requests") == "read"
    ), "the gate only lists open pull requests (it posts no comment since #20825)"


def test_the_runaway_notice_never_tells_a_reader_to_merge_directly() -> None:
    """#19785: PRs land through the merge train as merge commits; the notice must not say otherwise."""
    text = _WORKFLOW.read_text(encoding="utf-8")
    assert "past the runaway threshold" in text, "the notice moved -- re-point this guard"
    assert "--squash" not in text
    assert not re.search(r"gh pr merge\b", text)


_COUNT_QUERY = "is:pr+is:open"
_BRANCH_HEALTH = _REPO_ROOT / ".github" / "workflows" / "branch-health-report.yml"
_PRE_FIX_FIXTURE = "gh pr list --state open --json number,title \\\n  | jq length\n"


def _joined_commands(text: str) -> list[str]:
    """Join backslash-continued shell lines into whole commands.

    Comment-only physical lines are dropped BEFORE joining (so a commented line
    ending in `\\` cannot swallow the next real command) and trailing inline
    `# ...` comments are stripped. Not quote-aware: a `#` preceded by whitespace
    inside a quoted string is treated as a comment start.
    """
    lines = []
    for raw in text.splitlines():
        if raw.lstrip().startswith("#"):
            continue
        lines.append(re.sub(r"\s+#.*$", "", raw))
    return "\n".join(lines).replace("\\\n", " ").splitlines()


def _uncapped_pr_lists(text: str) -> list[str]:
    """Every `gh pr list` command without --limit (only --head queries are exempt)."""
    return [c for c in _joined_commands(text) if "gh pr list" in c and "--head" not in c and "--limit" not in c]


def test_a_commented_continuation_does_not_swallow_the_next_command() -> None:
    """Self-check: `# note \\` must not glue the following real command onto a comment."""
    text = "# see gh pr list --limit 5 \\\ngh pr list --state open\n"
    assert _uncapped_pr_lists(text) == ["gh pr list --state open"]
    assert _joined_commands("echo hi # gh pr list --state open\n") == ["echo hi"]


def test_search_is_not_exempt_from_the_limit() -> None:
    """`gh pr list --search` is capped at 30 too."""
    assert _uncapped_pr_lists("gh pr list --search 'is:open'\n")


def test_the_uncapped_check_rejects_the_pre_fix_continued_command() -> None:
    """Self-check: a continued `gh pr list` with no --limit on any line must be flagged."""
    assert _uncapped_pr_lists(_PRE_FIX_FIXTURE), "the detector is vacuous on the pre-fix form"
    assert not _uncapped_pr_lists(_PRE_FIX_FIXTURE.replace("--json", "--limit 1000 --json"))


def test_the_count_cannot_silently_cap_at_the_gh_default() -> None:
    """#22625: `gh pr list` returns 30 rows unless `--limit` is given.

    Counting its rows made the runaway notice read 29 with ~150 open PRs. The
    count must come from the search total at every call site, and any
    `gh pr list` in the gate, the open-list script or the health report must
    carry an explicit `--limit`.
    """
    block = _gate_run_block()
    health = _BRANCH_HEALTH.read_text(encoding="utf-8")
    script = _SCRIPT.read_text(encoding="utf-8")
    for name, text in (
        ("pr-queue-gate.yml", block),
        ("branch-health-report.yml", health),
        ("pr-queue-open-list.sh", script),
    ):
        count_lines = [c for c in _joined_commands(text) if "search/issues" in c]
        assert count_lines, f"{name}: no search/issues count"
        assert all(_COUNT_QUERY in c and ".total_count" in c for c in count_lines), name
        assert all("incomplete_results" in c for c in count_lines), f"{name}: partial search accepted as exact"
    assert not re.search(r"gh pr list[^\n]*length", block), "counting rows of gh pr list caps at 30"
    for text in (block, _SCRIPT.read_text(encoding="utf-8"), health):
        assert not _uncapped_pr_lists(text), f"uncapped gh pr list: {_uncapped_pr_lists(text)}"
    assert "--limit" in " ".join(c for c in _joined_commands(_SCRIPT.read_text(encoding="utf-8")) if "gh pr list" in c)


def test_branch_health_count_failure_reports_unknown_not_zero() -> None:
    """A failed count must not read as "0 open PRs"; the step stays non-fatal."""
    health = _BRANCH_HEALTH.read_text(encoding="utf-8")
    count = [c for c in _joined_commands(health) if "search/issues" in c]
    assert count and all('echo "0"' not in c and "|| echo" in c for c in count), count
    assert "open_prs=0" not in health
