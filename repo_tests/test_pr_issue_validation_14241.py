# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The issue-link gate's decisions, exercised by running the workflow's own script.

The script block is extracted from the YAML and executed with bash rather than
reimplemented here. A second copy of the rule would drift from the first, and
then the test would be asserting the copy (#14241).

Lives in ``repo_tests/`` rather than beside the workflow: ci.yml's shard command
passes an explicit path list (``autobot-backend autobot_shared autobot-tts-worker
repo_tests tools scripts pipeline-scripts``) and ``.github/`` is not on it, so a
test placed there is collected by a bare local ``pytest`` and by nothing in CI --
present, passing locally, and never run where it matters.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml
from repo_tests import _reach
from repo_tests._paths import repo_root

from tools.lint._comment_syntax import code_lines
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_WORKFLOW = repo_root() / ".github" / "workflows" / "pr-issue-validation.yml"


_STEP_NAME = "Validate PR issue linkage"


def _script() -> str:
    """The linkage step's shell body, selected BY NAME.

    #15492: this used to assert the job had exactly one ``run:`` step and take
    it. That held only while the job did one thing -- adding a second step
    (the same-scope batching gate) failed eight tests at once, none of them for
    a reason connected to what they assert. Selecting by name keeps the
    extraction unambiguous without pinning the job to a single step.
    """
    document = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
    steps = document["jobs"]["validate"]["steps"]
    named = [step["run"] for step in steps if step.get("name") == _STEP_NAME and "run" in step]
    assert len(named) == 1, (
        f"expected exactly one step named {_STEP_NAME!r} carrying a `run:` body, "
        f"found {len(named)}. If the step was renamed, update _STEP_NAME here too."
    )
    return named[0]


def _decide(tmp_path: Path, *, branch: str, body: str, is_fork: str = "false") -> tuple[int, str]:
    output = tmp_path / "github_output"
    output.touch()
    body_file = tmp_path / "pr_body"  # #20825: the step reads the body from pr-context's file, not an env var
    body_file.write_text(body, encoding="utf-8")
    result = subprocess.run(
        ["bash", "-c", _script()],
        env={
            "PATH": "/usr/bin:/bin",
            "PR_BODY_FILE": str(body_file),
            "PR_ADMITTED": "true",
            "PR_BRANCH": branch,
            "PR_NUMBER": "1",
            "PR_TITLE": "test",
            "PR_IS_FORK": is_fork,
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, output.read_text(encoding="utf-8") + result.stdout


def test_the_script_block_was_actually_extracted():
    """An empty script would make bash exit 0 and every test below pass."""
    script = _script()

    assert "EXPECTED_ISSUE" in script
    assert len(script.splitlines()) > 30


# ---------------------------------------------------------------------------
# The behaviour that already worked, and must keep working
# ---------------------------------------------------------------------------


def test_a_branch_matching_its_body_passes(tmp_path):
    code, out = _decide(tmp_path, branch="issue-14241", body="Closes #14241")

    assert code == 0 and "status=success" in out


def test_a_branch_with_no_issue_token_is_skipped(tmp_path):
    """Promotion, manual and dependabot branches must never be blocked."""
    code, out = _decide(tmp_path, branch="dependabot/pip/urllib3-2.0.0", body="")

    assert code == 0 and "status=skipped" in out


def test_a_body_with_no_keyword_still_fails(tmp_path):
    code, out = _decide(tmp_path, branch="issue-14241", body="This mentions 14241 in prose.")

    assert code == 1 and "status=failure" in out


@pytest.mark.parametrize("body", ["This mentions 14241 in prose.", "Refs #99999"])
def test_a_refusal_advises_refs_and_never_a_closing_keyword(tmp_path, body):
    """#22900 AC3: OWNER_RULES row 35 is Refs, never Closes, so no refusal may tell an author
    to write a closing keyword -- the check still accepts one, it is just never advised."""
    code, out = _decide(tmp_path, branch="issue-14241", body=body)
    advice = [line for line in out.splitlines() if line.startswith("::error::")]

    assert code == 1 and any("'Refs #14241'" in line for line in advice)
    assert not [line for line in advice if re.search(r"'(Closes|Fixes|Resolves) #", line)]


def test_a_same_repo_branch_naming_the_wrong_issue_still_fails(tmp_path):
    """The relaxation is fork-only. Renaming an in-repo branch costs nothing, so
    a mismatch there stays a real signal rather than an unfixable accident."""
    code, out = _decide(tmp_path, branch="issue-14241", body="Closes #99999")

    assert code == 1 and "status=failure" in out


# ---------------------------------------------------------------------------
# #14241 — the fork case
# ---------------------------------------------------------------------------


def test_a_fork_branch_naming_the_wrong_issue_passes_on_an_explicit_close(tmp_path):
    """The reproduction: #14146's branch was `fix/issue-13162-...` while the PR
    actually fixed #14235. A maintainer cannot rename a fork branch, so the only
    green path was linking an issue the PR did not address."""
    code, out = _decide(tmp_path, branch="fix/issue-13162-1786528649", body="Closes #14235", is_fork="true")

    assert code == 0 and "status=success" in out


def test_a_fork_with_refs_and_a_number_passes(tmp_path):
    """OWNER_RULES row 35 makes `Refs #N` the way to link an issue with ACs, so a
    fork whose branch names another issue must be able to say it with `Refs`."""
    code, out = _decide(tmp_path, branch="fix/issue-13162-1786528649", body="Refs #14235", is_fork="true")

    assert code == 0 and "status=success" in out


def test_a_fork_with_refs_and_no_number_does_not_qualify(tmp_path):
    """`Refs` must name a concrete issue. `Part of #14235` satisfies requirement
    (a) but is not an override keyword, so the bare `Refs` is what is tested."""
    code, out = _decide(
        tmp_path,
        branch="fix/issue-13162-1786528649",
        body="Part of #14235. Refs the parser rewrite.",
        is_fork="true",
    )

    assert code == 1 and "status=failure" in out


def test_a_fork_with_a_bare_closing_verb_does_not_qualify(tmp_path):
    """The body must name a NUMBER, not merely use the word.

    `Part of #14235` satisfies requirement (a), so this body reaches the fork check
    with prose that says "closes" about nothing in particular. A keyword-only
    match would let that override the branch. The first version of this test used
    a body with no keyword at all, so it failed at requirement (a) and proved
    nothing about the fork path.
    """
    code, out = _decide(
        tmp_path,
        branch="fix/issue-13162-1786528649",
        body="Part of #14235. This closes the gap in the parser.",
        is_fork="true",
    )

    assert code == 1 and "status=failure" in out


def test_a_fork_naming_its_own_branch_issue_still_takes_the_normal_path(tmp_path):
    """The relaxation is a fallback, not a replacement — a correct fork PR must
    not start depending on it."""
    code, out = _decide(tmp_path, branch="fix/issue-14235-1", body="Closes #14235", is_fork="true")

    assert code == 0 and "status=success" in out and "#14241" not in out


def test_the_mva_form_is_unaffected(tmp_path):
    code, out = _decide(tmp_path, branch="issue-MVA-3244", body="Closes MVA-3244")

    assert code == 0 and "status=success" in out


def test_a_superstring_does_not_count_as_the_issue(tmp_path):
    """#19464 must not satisfy a branch implying 9464."""
    code, out = _decide(tmp_path, branch="issue-9464", body="Closes #19464")

    assert code == 1 and "status=failure" in out


# ---------------------------------------------------------------------------
# What the relaxation must NOT accept (found in review of #14251).
#
# The first version checked only that *some* closing keyword and *some* number
# appeared. It could not tell a claim from a coincidence, while the PR body
# described it as "an explicit claim naming a concrete issue".
#
# What this gate can and cannot do, stated plainly: it verifies a claim was
# MADE. It cannot verify the claim is the RIGHT one — no gate can, and the
# strict path never could either (name a branch `issue-1`, write `Closes #1`,
# and it passes today). Relevance is review's job. These tests hold the line at
# "a human wrote a deliberate reference", which is the part a machine can check.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "This encloses #14235 for context.",
        "Change discloses #14235 in the log.",
        "The handler self-closes #14235 on timeout.",
    ],
)
def test_a_word_merely_containing_a_keyword_does_not_qualify(tmp_path, body):
    """No left word boundary meant `encloses` matched `closes` as a substring."""
    code, out = _decide(tmp_path, branch="fix/issue-13162-1786528649", body=body + " Part of #14235", is_fork="true")

    assert code == 1 and "status=failure" in out


def test_a_keyword_inside_fenced_code_does_not_qualify(tmp_path):
    """A body pasting the PR template as an example is illustrating, not claiming."""
    body = "Part of #14235\n\nTemplate for future PRs:\n```\nRefs #14235\nCloses #14235\n```\n"
    code, out = _decide(tmp_path, branch="fix/issue-13162-1786528649", body=body, is_fork="true")

    assert code == 1 and "status=failure" in out


def test_a_real_claim_outside_the_fence_still_qualifies(tmp_path):
    """Stripping fenced code must not swallow a genuine claim elsewhere."""
    body = "Closes #14235\n\nExample of the old form:\n```\nRefs #1\n```\n"
    code, out = _decide(tmp_path, branch="fix/issue-13162-1786528649", body=body, is_fork="true")

    assert code == 0 and "status=success" in out


@pytest.mark.parametrize("body", ["Closes #0", "Fixes #0.", "Resolves MVA-0", "Refs #0"])
def test_issue_zero_does_not_qualify(tmp_path, body):
    """No issue can be number zero, so this is never an author naming something."""
    code, out = _decide(tmp_path, branch="fix/issue-13162-1786528649", body=body, is_fork="true")

    assert code == 1 and "status=failure" in out


def test_the_tightening_did_not_break_the_ordinary_case(tmp_path):
    """A keyword at the very start of the body has no character to its left."""
    code, out = _decide(tmp_path, branch="fix/issue-13162-1786528649", body="Closes #14235", is_fork="true")

    assert code == 0 and "status=success" in out


def test_a_keyword_after_punctuation_still_qualifies(tmp_path):
    code, out = _decide(
        tmp_path,
        branch="fix/issue-13162-1786528649",
        body="Summary of the change.\n\n(Closes #14235)",
        is_fork="true",
    )

    assert code == 0 and "status=success" in out


# ---------------------------------------------------------------------------
# A large body must not race the pipe (printf | grep -q under pipefail: SIGPIPE)
# ---------------------------------------------------------------------------

# One env var is capped at MAX_ARG_STRLEN (128 KiB) by the kernel, so this is the
# largest body the gate can ever be handed; it is ~2x the 64 KiB pipe buffer.
_LARGE_BODY_FILLER = "x" * 120_000


def test_a_large_body_whose_link_is_on_the_first_line_passes_every_time(tmp_path):
    """`grep -q` exits on the first match; a producer still writing gets SIGPIPE and
    pipefail then reports no match. It was a race, so one run proves nothing."""
    body = "Closes #14241\n" + _LARGE_BODY_FILLER
    for attempt in range(25):
        code, out = _decide(tmp_path, branch="issue-14241", body=body)
        assert code == 0 and "status=success" in out, f"attempt {attempt}: {out[-200:]}"


# A producer piped (`|` or `|&`) into an early-exiting grep: `grep -q` / `--quiet`, any
# producer, behind wrappers (sudo, xargs, timeout N, env A=b, ...), with -q before or after
# the pattern. Quoted pattern text may itself contain `|`, `;` or `&`.
# A wrapper option may carry an operand (`sudo -u root`, `timeout -s KILL 5`, `xargs -I {}`,
# `env -u NAME`, `nice -n 5`, `stdbuf -o0`): the operand is a following non-option word.
_WRAPPER_ARG = r"(?:-\S+(?:\s+[^\s|;&-]\S*)?|\w+=\S*|\d+[smhd]?)"
_WRAPPERS = r"(?:(?:sudo|xargs|timeout|env|nice|nohup|stdbuf|command|exec)\b(?:\s+" + _WRAPPER_ARG + r")*\s+)*"
_GREP_ARG = r"""(?:"[^"]*"|'[^']*'|[^|;&\n"'])"""
_PIPE_INTO_QUIET_GREP = re.compile(
    r"(?<!\|)\|&?(?!\|)\s*"
    + _WRAPPERS
    + r"(?:e|f)?grep\s+(?:"
    + _GREP_ARG
    + r"*?\s)?(?:-[A-Za-z]*q[A-Za-z]*|--quiet)\b"
)


_MATCHING_PIPELINES = (
    "producer | sudo -u root grep -q hit",
    "producer | sudo -g adm -u root grep hit -q",
    "producer | timeout -s KILL 5 grep --quiet hit",
    "producer | timeout -k 2s -s TERM 9 grep -q hit",
    "producer | env -u NAME grep -q hit",
    "producer | nice -n 5 grep -q hit",
    "producer | stdbuf -o0 -e0 grep -q hit",
    "producer | xargs -I {} -n 1 grep -q hit",
    "producer |& sudo -u root grep -q hit",
    "producer |& grep -q hit",
)
_NON_MATCHING_PIPELINES = (
    "producer | sudo -u root grep hit",
    "producer | sudo -g adm -u root grep hit",
    "producer | timeout -s KILL 5 grep hit",
    "producer | timeout -k 2s -s TERM 9 grep hit",
    "producer | env -u NAME grep hit",
    "producer | nice -n 5 grep hit",
    "producer | stdbuf -o0 -e0 grep hit",
    "producer | xargs -I {} -n 1 grep hit",
    "producer |& sudo -u root grep hit",
    "producer |& grep hit",
    "producer || sudo -u root grep -q hit",
)


@pytest.mark.parametrize("line", _MATCHING_PIPELINES)
def test_the_quiet_grep_detector_matches_wrapper_operands_and_stderr_pipes(line):
    assert _PIPE_INTO_QUIET_GREP.search(line), line


@pytest.mark.parametrize("line", _NON_MATCHING_PIPELINES)
def test_the_quiet_grep_detector_ignores_the_same_pipelines_without_q(line):
    assert not _PIPE_INTO_QUIET_GREP.search(line), line


@pytest.mark.parametrize(
    ("text", "matches"),
    [
        ("producer |&\n  grep -q hit\n", True),
        ("producer |\n  sudo -u root grep -q hit\n", True),
        ("producer \\\n  |& grep -q hit\n", True),
        ("producer |&\n  grep hit\n", False),
        ("producer ||\n  grep -q hit\n", False),
        ("producer \\\n  | sudo -u root grep hit\n", False),
    ],
)
def test_the_continuation_joiner_folds_pipes_and_backslashes_into_one_line(text, matches):
    found = any(_PIPE_INTO_QUIET_GREP.search(line) for line in _logical_lines(text))
    assert found is matches, text


def _pipefail_active(document: dict, job: dict, step: dict) -> bool:
    """GitHub's default `bash -e {0}` has no pipefail; `shell: bash` (or an
    explicit `set -o pipefail` in the body) does."""
    shell = step.get("shell") or job.get("defaults", {}).get("run", {}).get("shell")
    shell = shell or document.get("defaults", {}).get("run", {}).get("shell") or ""
    body = step["run"]
    return "pipefail" in body or shell.strip() == "bash" or "pipefail" in shell


def test_no_workflow_step_under_pipefail_pipes_a_producer_into_quiet_grep():
    """The class, not the instance: any `producer | grep -q` in a run block whose
    shell has pipefail. A step with no pipefail (the default shell) is exempt: there
    the pipeline status is grep's alone, so an early exit cannot fail it."""
    offenders = []
    for path in (repo_root() / rel for rel in sorted(tracked_paths(repo_root(), ".github/workflows/*.y*ml"))):
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for job_id, job in (document.get("jobs") or {}).items():
            for step in job.get("steps", []) if isinstance(job, dict) else []:
                if "run" not in step or not _pipefail_active(document, job, step):
                    continue
                code = "\n".join(c.text for c in code_lines(step["run"], name="step.sh"))
                for line in code.replace("\\\n", " ").splitlines():
                    if _PIPE_INTO_QUIET_GREP.search(line):
                        offenders.append(f"{path.name}:{job_id}:{step.get('name')}: {line.strip()[:80]}")

    assert not offenders, f"producer piped into grep -q under pipefail: {offenders}"


# `set -euo pipefail`, `set -o errexit -o pipefail`, `set -e -o nounset -o pipefail`, ...
_SET_PIPEFAIL = re.compile(r"\bset\s+(?:-o\s+\w+\s+|-\w+\s+)*-\w*o\s+pipefail")


# Every tracked shell script: by suffix (`.sh`, Ansible `.sh.j2`) or, for extensionless files
# (git hooks, wrappers), by a bash/sh shebang, so a new script cannot dodge a suffix. Classified
# from ONE enumeration of the tree rather than per-suffix pathspecs, so no root-relative glob is
# declared that the python filter does not cover; actionlint.yml's trigger covers `**/*.sh`, `**/*.sh.j2`
# and the directories holding the extensionless shebang scripts (a new such directory needs adding there).
_SHELL_SUFFIXES = (".sh", ".sh.j2")
_SHEBANG = re.compile(rb"#!\s*(?:/usr/bin/env\s+(?:-S\s+)?)?\S*?(?:ba)?sh\b")


def _is_shell_script(root: Path, rel: str) -> bool:
    name = Path(rel).name
    if name.endswith(_SHELL_SUFFIXES):
        return True
    path = root / rel
    if "." in name or not path.is_file() or path.is_symlink():
        return False
    return bool(_SHEBANG.match(path.read_bytes()[:200]))


def _shell_script_paths(root: Path) -> list[Path]:
    """Tracked shell scripts under *root*; empty on an empty tree so the reach floor refuses it."""
    try:
        tracked = tracked_paths(root, "*", exclude=("node_modules",))
    except EmptyEnumeration:
        return []
    return [root / rel for rel in sorted(tracked) if _is_shell_script(root, rel)]


def _join_continuations(text: str) -> str:
    """Fold backslash-newline continuations into one line, as the shell does before parsing."""
    return re.sub(r"\\\n\s*", " ", text)


def _has_pipefail(text: str) -> bool:
    return bool(_SET_PIPEFAIL.search(_join_continuations(text)))


def _scripts_under_pipefail(root: Path) -> list[Path]:
    return [
        path for path in _shell_script_paths(root) if _has_pipefail(path.read_text(encoding="utf-8", errors="replace"))
    ]


#: MEASURED against this tree by reading it: 282 tracked shell scripts (`*.sh`, `*.sh.j2`, plus
#: extensionless files with a bash/sh shebang), 125 of them carrying `set ... -o pipefail`. The
#: former hand-rolled floor of 100 was carried across, not measured (#15928); `floor=` pins the
#: count minus half the window (`floor=115, growth=20`: legal for 105..125 at 125 scripts), so ordinary new pipefail
#: scripts do not turn it stale while a scan that collapses still fails.
REACH = _reach.declare(
    "shell-scripts-under-pipefail",
    discover=_scripts_under_pipefail,
    floor=115,
    growth=20,
    what="tracked shell scripts under pipefail",
)


def _logical_lines(text: str) -> list[str]:
    """Join `\\` continuations and lines ending in `|` or `|&`, so `cmd \\ \\n | grep -q` is one line."""
    joined = _join_continuations(text)
    joined = re.sub(r"(?<!\|)(\|&?)\s*\n\s*", r"\1 ", joined)
    return joined.splitlines()


def test_no_shell_script_under_pipefail_pipes_a_producer_into_quiet_grep():
    """The script half of the class: a file with `set -o pipefail` (any flag mix) must
    not pipe a producer into `grep -q`, including across a continued line."""
    offenders = []
    for path in REACH.examined(repo_root()):
        text = path.read_text(encoding="utf-8", errors="replace")
        code = "\n".join(c.text for c in code_lines(text, name=path.name))
        for line in _logical_lines(code):
            if _PIPE_INTO_QUIET_GREP.search(line):
                offenders.append(f"{path.relative_to(repo_root())}: {line.strip()[:90]}")

    assert not offenders, f"producer piped into grep -q under pipefail: {offenders}"


@pytest.mark.parametrize(
    ("name", "body", "is_script"),
    [
        ("hook", b"#!/usr/bin/env bash\nset -o pipefail\n", True),
        ("wrapper", b"#!/bin/sh\nexit 0\n", True),
        ("tool", b"#!/usr/bin/env python3\nprint(1)\n", False),
        ("notes", b"just prose, no interpreter line\n", False),
        ("run.sh", b"echo suffix-named needs no shebang\n", True),
        ("tmpl.sh.j2", b"echo templated\n", True),
        ("data.txt", b"#!/bin/bash\n", False),
    ],
)
def test_shell_detection_admits_scripts_and_rejects_the_rest(tmp_path: Path, name: str, body: bytes, is_script: bool):
    """Contrast pair for the shebang/suffix detector: it admits extensionless bash/sh scripts and
    suffix-named ones, and rejects an extensionless non-shell file and a dotted non-script name."""
    (tmp_path / name).write_bytes(body)
    assert _is_shell_script(tmp_path, name) is is_script


@pytest.mark.parametrize(
    ("text", "under_pipefail"),
    [
        ("set -euo \\\n  pipefail\nproducer | grep -q hit\n", True),
        ("set -euo \\\n  nounset\nproducer | grep -q hit\n", False),
        ("set -euo pipefail\n", True),
        ("set -eu\n", False),
    ],
)
def test_pipefail_detection_joins_backslash_continuations(text: str, under_pipefail: bool):
    """Contrast pair: `set -euo \\<newline> pipefail` enables pipefail, the same shape without it does not."""
    assert _has_pipefail(text) is under_pipefail
