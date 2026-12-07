# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every `gh` call in a workflow, composite action or CI script goes through `retry_gh` (#22828).

One GitHub 502 on a bare `gh` call turned a job red before any code was tested (#22828: `frontend-related-specs`
on PR #22481). `scripts/lib/retry.sh` is the ONE retry for a transient GitHub failure: `retry_gh <subcommand> ...`
(or `retry_transient ... gh ...` when a caller needs its own attempt count) with the pattern defined once as
`GH_TRANSIENT_ERE`. This guard fails on:

* a `gh` invocation in `.github/workflows`, `.github/actions` or `scripts/ci` that is neither wrapped nor carries a
  `# gh-no-retry: <reason>` comment (same logical command, or the line before it) with a non-empty reason. The
  exception is for a call that is not safe to repeat, such as one that creates a comment: a 502 can arrive after
  the server acted, and a retry would post it twice;
* the transient pattern appearing in more than one file.

Comments and string literals are not invocations (`MANUAL="Open it by hand: gh pr create ..."`), but a
`$(...)` inside a double-quoted string is code, so `x="$(gh api ...)"` is.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from repo_tests._paths import repo_root

_ROOT = repo_root()
_SCANNED_TREES = ((".github", "workflows"), (".github", "actions"), ("scripts", "ci"), ("scripts", "lib"))
_SUFFIXES = {(".github", "workflows"): {".yml", ".yaml"}, (".github", "actions"): {".yml", ".yaml", ".sh"}}
_CI_SCRIPT_SUFFIXES = {".sh"}
_RETRY_LIB = "scripts/lib/retry.sh"
#: Scripts outside the scanned trees that a workflow runs (`branch-cleanup.yml` runs cleanup-worktrees.sh). The other
#: `scripts/*.sh` are developer-run tools no workflow executes, so they are not scanned.
_CI_RUN_SCRIPTS = (("scripts", "cleanup-worktrees.sh"),)
#: Wrapped `gh` calls counted by reading each file: branch-guards.sh has 3, cleanup-worktrees.sh has 4.
_BRANCH_PRUNING_WRAPPED = {"scripts/lib/branch-guards.sh": 3, "scripts/cleanup-worktrees.sh": 4}
#: Two alternatives of the pattern that exist together nowhere but in the one definition. Built from pieces so this
#: file does not itself carry the text it counts.
_PATTERN_MARKER = "server misbehaving" + "|" + "deadline exceeded"
_PATTERN_SEARCH_TREES = (".github", "scripts", "pipeline-scripts", "docker", "repo_tests")
_PATTERN_SEARCH_SUFFIXES = {".sh", ".yml", ".yaml", ".py", ".md", ".ere"}

#: `gh` as a command word with a subcommand: not `retry_gh`, `$GH`, `./gh`, `command -v gh &>/dev/null`.
_GH_CALL = re.compile(r"(?<![\w./$-])gh[ \t]+[a-z]")
_NO_RETRY = re.compile(r"#\s*gh-no-retry:\s*\S")
_RETRY_GH_CALL = re.compile(r"\bretry_gh[ \t]+[a-z]")


def _mask(line: str) -> str:
    """*line* with comments and string literals blanked, keeping `$(...)` inside double quotes as code."""
    out: list[str] = []
    stack: list[list] = [["code", 0]]
    i, n = 0, len(line)
    while i < n:
        ch, kind = line[i], stack[-1][0]
        if kind == "sq":
            if ch == "'":
                stack.pop()
                out.append(ch)
            else:
                out.append(" ")
        elif kind == "dq":
            if ch == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
                continue
            if ch == '"':
                stack.pop()
                out.append(ch)
            elif line.startswith("$(", i):
                stack.append(["cmd", 0])
                out.append("$(")
                i += 2
                continue
            else:
                out.append(" ")
        else:
            if ch == "\\" and i + 1 < n:
                out.append(line[i : i + 2])
                i += 2
                continue
            if ch == "'":
                stack.append(["sq", 0])
            elif ch == '"':
                stack.append(["dq", 0])
            elif ch == "#" and kind == "code" and (i == 0 or line[i - 1].isspace()):
                out.append(" " * (n - i))
                break
            elif kind == "cmd" and ch == "(":
                stack[-1][1] += 1
            elif kind == "cmd" and ch == ")":
                if stack[-1][1] == 0:
                    stack.pop()
                else:
                    stack[-1][1] -= 1
            out.append(ch)
        i += 1
    return "".join(out)


def _logical_commands(lines: list[str]) -> list[tuple[int, int]]:
    """(first, last) physical line indexes of each command, joining backslash continuations."""
    spans, start = [], 0
    while start < len(lines):
        end = start
        while end + 1 < len(lines) and _mask(lines[end]).rstrip().endswith("\\"):
            end += 1
        spans.append((start, end))
        start = end + 1
    return spans


def bare_gh_calls(text: str) -> tuple[list[tuple[int, str]], int]:
    """(bare invocations as (line number, line), count of wrapped or excused invocations) in *text*."""
    lines = text.splitlines()
    bare: list[tuple[int, str]] = []
    covered = 0
    for first, last in _logical_commands(lines):
        joined = " ".join(_mask(line) for line in lines[first : last + 1])
        covered += len(_RETRY_GH_CALL.findall(joined))
        for call in _GH_CALL.finditer(joined):
            command = re.split(r"[;|&(]", joined[: call.start()])[-1]
            window = lines[max(first - 1, 0) : last + 1]
            if re.search(r"\bretry_transient\b", command) or any(_NO_RETRY.search(line) for line in window):
                covered += 1
            else:
                bare.append((first + 1, lines[first].strip()))
    return bare, covered


def _ci_files() -> list[Path]:
    """Every workflow, composite-action and CI-script file the guard reads."""
    found: list[Path] = []
    for tree in _SCANNED_TREES:
        suffixes = _SUFFIXES.get(tree, _CI_SCRIPT_SUFFIXES)
        for folder, _dirs, names in os.walk(_ROOT.joinpath(*tree)):
            found += [Path(folder) / name for name in names if Path(name).suffix in suffixes]
    found += [_ROOT.joinpath(*parts) for parts in _CI_RUN_SCRIPTS]
    # retry.sh DEFINES retry_gh and so contains the one `gh "$@"`; it is the wrapper, not a caller.
    return sorted(path for path in found if path.relative_to(_ROOT).as_posix() != _RETRY_LIB)


def _scan_repo() -> tuple[list[str], int]:
    """(violations as `path:line: text`, count of wrapped or excused invocations) over the CI files."""
    violations: list[str] = []
    covered = 0
    for path in _ci_files():
        bare, ok = bare_gh_calls(path.read_text(encoding="utf-8"))
        covered += ok
        violations += [f"{path.relative_to(_ROOT).as_posix()}:{number}: {text}" for number, text in bare]
    return violations, covered


def test_every_gh_call_in_ci_goes_through_retry_gh_or_says_why_not() -> None:
    violations, covered = _scan_repo()
    assert not violations, (
        "a bare `gh` call fails the job on one GitHub 502 (#22828). Use `retry_gh <subcommand> ...` after "
        'source "$GITHUB_WORKSPACE/scripts/lib/retry.sh" (the job must check out scripts/lib), or, for a call '
        "that is not safe to repeat, add `# gh-no-retry: <reason>` on the same or the previous line:\n"
        + "\n".join(violations)
    )
    assert covered >= 20, f"only {covered} wrapped gh calls seen: the scan looks at nothing (instrument check)"


def test_the_scan_reads_the_trees_it_claims_to() -> None:
    names = {path.relative_to(_ROOT).as_posix() for path in _ci_files()}
    assert len(names) >= 40, f"only {len(names)} CI files scanned"
    assert ".github/workflows/ci.yml" in names
    assert ".github/actions/pr-context/pr_context.sh" in names
    assert "scripts/ci/dispatch_satellites.sh" in names
    assert "scripts/lib/branch-guards.sh" in names
    assert "scripts/cleanup-worktrees.sh" in names
    assert _RETRY_LIB not in names


def test_the_branch_pruning_scripts_wrap_every_gh_call() -> None:
    """A `gh` failure read as "no PR" licenses a branch deletion, so these two files are held to their counts."""
    for relative, wrapped in _BRANCH_PRUNING_WRAPPED.items():
        bare, covered = bare_gh_calls((_ROOT / relative).read_text(encoding="utf-8"))
        assert not bare, f"{relative} has a bare gh call: {bare}"
        assert covered == wrapped, f"{relative}: {covered} wrapped gh calls seen, {wrapped} counted by reading"


def test_the_transient_pattern_has_one_home() -> None:
    homes = []
    for tree in _PATTERN_SEARCH_TREES:
        for folder, _dirs, names in os.walk(_ROOT / tree):
            for name in names:
                path = Path(folder) / name
                if path.suffix not in _PATTERN_SEARCH_SUFFIXES:
                    continue
                try:
                    if _PATTERN_MARKER in path.read_text(encoding="utf-8"):
                        homes.append(path.relative_to(_ROOT).as_posix())
                except (OSError, UnicodeDecodeError):
                    continue
    assert homes == [_RETRY_LIB], f"the gh transient pattern must live only in {_RETRY_LIB}; found it in {homes}"


def test_retry_gh_is_defined_beside_the_pattern() -> None:
    text = (_ROOT / "scripts" / "lib" / "retry.sh").read_text(encoding="utf-8")
    assert "GH_TRANSIENT_ERE=" in text
    assert re.search(r"^retry_gh\(\) \{ retry_transient .* \"\$\{GH_TRANSIENT_ERE\}\" gh \"\$@\"; \}$", text, re.M)


# Self-test: planted strings prove the detector flags what it must and passes what it must.
_PLANTED_BARE = "run: |\n  gh pr list --state open\n"
_PLANTED_WRAPPED = "run: |\n  retry_gh pr list --state open\n"
_PLANTED_SUBSTITUTION = '  pr="$(gh api repos/x/y)" || fail "no"\n'
_PLANTED_IF_NOT = '  if ! err=$(gh api --method DELETE "repos/$R" 2>&1); then\n'
_PLANTED_AFTER_AND = "  retry_gh pr view 1 && gh pr merge 1\n"
_PLANTED_TRANSIENT_CONTINUED = '  retry_transient 3 5 "${GH_TRANSIENT_ERE}" \\\n    gh workflow run a.yml\n'
_PLANTED_EXCUSED_SAME_LINE = (
    "  gh pr comment 1 --body hi  # gh-no-retry: creates a comment; a retry could post it twice\n"
)
_PLANTED_EXCUSED_PREVIOUS = (
    "  # gh-no-retry: creates a comment; a retry could post it twice\n  gh pr comment 1 --body hi\n"
)
_PLANTED_EXCUSED_CONTINUED = "  # gh-no-retry: creates a comment\n  gh pr comment 1 \\\n    --body hi\n"
_PLANTED_EMPTY_REASON = "  gh pr comment 1 --body hi  # gh-no-retry:\n"
_PLANTED_BLANK_REASON = "  # gh-no-retry:   \n  gh pr comment 1 --body hi\n"
_PLANTED_MESSAGES = (
    '  MANUAL="Open it by hand: gh pr create --base release"\n'
    '  echo "run gh api to see it"\n'
    "  echo 'gh issue list is how you check'\n"
    "  # gh pr view is what this step used to call\n"
    "  command -v gh &>/dev/null\n"
    "  x=$GH_TOKEN\n"
)


def test_self_test_a_bare_gh_line_is_flagged() -> None:
    assert [text for _n, text in bare_gh_calls(_PLANTED_BARE)[0]] == ["gh pr list --state open"]
    assert len(bare_gh_calls(_PLANTED_SUBSTITUTION)[0]) == 1
    assert len(bare_gh_calls(_PLANTED_IF_NOT)[0]) == 1
    assert len(bare_gh_calls(_PLANTED_AFTER_AND)[0]) == 1


def test_self_test_a_wrapped_line_passes() -> None:
    assert bare_gh_calls(_PLANTED_WRAPPED) == ([], 1)
    assert bare_gh_calls(_PLANTED_TRANSIENT_CONTINUED) == ([], 1)


def test_self_test_a_reasoned_exception_passes() -> None:
    for planted in (_PLANTED_EXCUSED_SAME_LINE, _PLANTED_EXCUSED_PREVIOUS, _PLANTED_EXCUSED_CONTINUED):
        assert bare_gh_calls(planted) == ([], 1), planted


def test_self_test_an_exception_without_a_reason_is_flagged() -> None:
    assert len(bare_gh_calls(_PLANTED_EMPTY_REASON)[0]) == 1
    assert len(bare_gh_calls(_PLANTED_BLANK_REASON)[0]) == 1


def test_self_test_messages_comments_and_other_words_are_not_invocations() -> None:
    assert bare_gh_calls(_PLANTED_MESSAGES) == ([], 0)
