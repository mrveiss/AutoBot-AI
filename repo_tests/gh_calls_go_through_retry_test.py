# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every `gh` call in a workflow, composite action or CI script goes through `retry_gh` (#22828).

One GitHub 502 on a bare `gh` call turned a job red before any code was tested (#22828: `frontend-related-specs`
on PR #22481). `scripts/lib/retry.sh` is the ONE retry for a transient GitHub failure: `retry_gh <subcommand> ...`
(or `retry_transient ... gh ...` when a caller needs its own attempt count) with the pattern defined once as
`GH_TRANSIENT_ERE`. This guard fails on:

* a `gh` invocation that is neither wrapped nor carries a `# gh-no-retry: <reason>` comment (same logical command,
  or the line before it) with a non-empty reason. The exception is for a call that is not safe to repeat, such as
  one that creates a comment: a 502 can arrive after the server acted, and a retry would post it twice. Scanned:
  the shell inside every `run:` of a workflow or composite action (never its `name:` or `description:` prose),
  `scripts/ci`, `scripts/lib`, and every `.sh` file a workflow or action run script invokes (derived from them);
* a script or `run:` step that calls `retry_gh`, `retry_gh_pr_create` or `retry_transient` without sourcing
  `scripts/lib/retry.sh` itself (a step is a fresh shell: the call would exit 127);
* the transient pattern appearing in more than one file.

Comments and string literals are not invocations (`MANUAL="Open it by hand: gh pr create ..."`), but a
`$(...)` inside a double-quoted string is code, so `x="$(gh api ...)"` is. Python scripts that shell out to `gh`
are not read here.
"""

from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path

from repo_tests._paths import repo_root

from tools.lint._comment_syntax import code_lines, markers_for, strip_trailing_comment

_ROOT = repo_root()
_SCANNED_TREES = ((".github", "workflows"), (".github", "actions"), ("scripts", "ci"), ("scripts", "lib"))
_SUFFIXES = {(".github", "workflows"): {".yml", ".yaml"}, (".github", "actions"): {".yml", ".yaml", ".sh"}}
_CI_SCRIPT_SUFFIXES = {".sh"}
_RETRY_LIB = "scripts/lib/retry.sh"
#: Scripts a workflow or action runs outside the scanned trees are DERIVED from the `.sh` paths in their `run:`
#: steps (`_invoked_scripts`), so the list cannot go stale. A bare name (`cd scripts && ./lint-conventions.sh`) is
#: looked up by file name in these trees.
_SCRIPT_INDEX_TREES = ("scripts", "pipeline-scripts", "docker", ".claude", ".github", "tools")
_SH_TOKEN = re.compile(r"[\w./$-]*[\w-]\.sh\b")
#: Wrapped `gh` calls counted by reading each file: branch-guards.sh has 3, cleanup-worktrees.sh has 4.
_BRANCH_PRUNING_WRAPPED = {"scripts/lib/branch-guards.sh": 3, "scripts/cleanup-worktrees.sh": 4}
#: Two alternatives of the pattern that exist together nowhere but in the one definition. Built from pieces so this
#: file does not itself carry the text it counts.
_PATTERN_MARKER = "server misbehaving" + "|" + "deadline exceeded"
_PATTERN_SEARCH_TREES = (".github", "scripts", "pipeline-scripts", "docker", "repo_tests")
_PATTERN_SEARCH_SUFFIXES = {".sh", ".yml", ".yaml", ".py", ".md", ".ere"}

#: `gh` as a command word with a subcommand: not `retry_gh`, `$GH`, `./gh`, `command -v gh &>/dev/null`.
#: A flag may come first (`gh -R x pr view`, `gh --repo x api ...`).
_GH_CALL = re.compile(r"(?<![\w./$-])gh[ \t]+[a-z-]")
_NO_RETRY = re.compile(r"#\s*gh-no-retry:\s*\S")  # matched against a line's real shell comment only
_RETRY_GH_CALL = re.compile(r"\bretry_gh(?:[ \t]+[a-z-]|_pr_create[ \t]+\S)")
#: A call of the retry helpers, and the line that makes them exist in the shell that calls them.
_USES_RETRY = re.compile(r"(?<![\w./$-])retry_(?:gh_pr_create|gh|transient)\b")
_SOURCES_RETRY = re.compile(r"^[ \t]*(?:source|\.)[ \t]+.*(?:retry|branch-guards)\.sh", re.M)
_RUN_KEY = re.compile(r"^(\s*(?:-\s+)?)run:[ \t]*(.*)$")
_BLOCK_SCALAR = re.compile(r"^[|>][+-]?\d*$")  # matched after the shared stripper cuts the header's YAML comment
_YAML_SUFFIXES = {".yml", ".yaml"}


def _mask_single_quoted(ch: str, stack: list[list], out: list[str]) -> int:
    """One character inside '...': blanked, the closing quote kept. Returns the characters consumed."""
    if ch == "'":
        stack.pop()
        out.append(ch)
    else:
        out.append(" ")
    return 1


def _mask_double_quoted(line: str, i: int, stack: list[list], out: list[str]) -> int:
    """One character inside "...": blanked, except a `$(` which opens code. Returns the characters consumed."""
    ch = line[i]
    if ch == "\\" and i + 1 < len(line):
        out.append("  ")
        return 2
    if ch == '"':
        stack.pop()
        out.append(ch)
    elif line.startswith("$(", i):
        stack.append(["cmd", 0])
        out.append("$(")
        return 2
    else:
        out.append(" ")
    return 1


def _mask_code(line: str, i: int, stack: list[list], out: list[str]) -> int:
    """One character of code (top level or inside `$(...)`): a quote opens a string, `#` a comment. Returns the
    characters consumed (the rest of the line for a comment)."""
    ch, kind, n = line[i], stack[-1][0], len(line)
    if ch == "\\" and i + 1 < n:
        out.append(line[i : i + 2])
        return 2
    if ch == "'" and "'" in line[i + 1 :]:
        stack.append(["sq", 0])
    elif ch == '"':
        stack.append(["dq", 0])
    elif ch == "#" and kind == "code" and (i == 0 or line[i - 1].isspace()):
        out.append(" " * (n - i))
        return n - i
    elif kind == "cmd" and ch == "(":
        stack[-1][1] += 1
    elif kind == "cmd" and ch == ")":
        if stack[-1][1] == 0:
            stack.pop()
        else:
            stack[-1][1] -= 1
    out.append(ch)
    return 1


def _scan(line: str) -> tuple[str, str]:
    """(*line* with comments and string literals blanked, the shell comment on it or "").

    A `$(...)` inside double quotes stays code. The comment is read here, where `#` is known to open one: a `#`
    inside a string is not a comment, so `echo "# gh-no-retry: x"; gh pr list` has none."""
    out: list[str] = []
    stack: list[list] = [["code", 0]]
    i, comment = 0, ""
    while i < len(line):
        kind = stack[-1][0]
        if kind == "sq":
            i += _mask_single_quoted(line[i], stack, out)
        elif kind == "dq":
            i += _mask_double_quoted(line, i, stack, out)
        else:
            if kind == "code" and line[i] == "#" and (i == 0 or line[i - 1].isspace()):
                comment = line[i:]
            i += _mask_code(line, i, stack, out)
    return "".join(out), comment


def _mask(line: str) -> str:
    """*line* with comments and string literals blanked, keeping `$(...)` inside double quotes as code."""
    return _scan(line)[0]


def _joined(lines: list[str]) -> str:
    """The masked *lines* of one command as a single line, each continuation backslash dropped."""
    return " ".join(_mask(line).rstrip().removesuffix("\\") for line in lines)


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
        joined = _joined(lines[first : last + 1])
        covered += len(_RETRY_GH_CALL.findall(joined))
        for call in _GH_CALL.finditer(joined):
            command = re.split(r"[;|&(]", joined[: call.start()])[-1]
            window = lines[max(first - 1, 0) : last + 1]
            if re.search(r"\bretry_transient\b", command) or any(_NO_RETRY.match(_scan(line)[1]) for line in window):
                covered += 1
            else:
                bare.append((first + 1, lines[first].strip()))
    return bare, covered


def run_blocks(text: str) -> list[tuple[int, list[str]]]:
    """(index of first line, lines) of each `run:` script in a workflow or action file; no other YAML is shell.

    A block scalar (`run: |`, `run: >-`) is every following line indented deeper than the key; an inline
    `run: cmd` is its one line, with the key and any surrounding quotes dropped."""
    lines = text.splitlines()
    blocks: list[tuple[int, list[str]]] = []
    i = 0
    while i < len(lines):
        match = _RUN_KEY.match(lines[i])
        i += 1
        if not match:
            continue
        key_col, rest = len(match.group(1)), match.group(2)
        if not _BLOCK_SCALAR.match(strip_trailing_comment(rest, markers_for("run.yml")).rstrip()):
            quoted = len(rest) > 1 and rest[0] in "'\"" and rest[-1] == rest[0]
            blocks.append((i - 1, [rest[1:-1] if quoted else rest]))
            continue
        start = i
        while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > key_col):
            i += 1
        blocks.append((start, lines[start:i]))
    return blocks


def run_script_lines(text: str) -> list[str]:
    """*text* with every line outside a `run:` script blanked, so line numbers still point into the file."""
    out = [""] * len(text.splitlines())
    for start, lines in run_blocks(text):
        out[start : start + len(lines)] = lines
    return out


_HEREDOC_START = re.compile(r"<<(-?)[ \t]*(?:'([^']+)'|\"([^\"]+)\"|\\?(\w+))")
_LET = re.compile(r"^\s*let\s")


def _without_arithmetic(line: str) -> str:
    """*line* with every `$((...))` / `((...))` span removed, nesting counted, so a shift in one is not a heredoc."""
    out, depth, i = [], 0, 0
    while i < len(line):
        if line.startswith("((", i) and (depth or i == 0 or line[i - 1] in "$ \t;&|"):
            depth, i = depth + 2, i + 2
            continue
        if depth and line[i] in "()":
            depth += 1 if line[i] == "(" else -1
        elif not depth:
            out.append(line[i])
        i += 1
    return "".join(out)


def _heredoc_closers(line: str) -> list[str]:
    """The delimiter of every heredoc *line* opens, in order; `<<<`, `let`, and `<<` inside `((...))` open none."""
    if _LET.match(line):
        return []
    plain = _without_arithmetic(line).replace("<<<", "")
    return [next(g for g in m.groups()[1:] if g) for m in _HEREDOC_START.finditer(plain)]


def _outside_heredocs(lines: list[str]) -> list[str]:
    """*lines* with each heredoc body blanked (line numbers kept): the body is data a command reads, not shell."""
    out, closers = [], []
    for line in lines:
        if closers:
            out.append("")
            if line.strip() == closers[0]:  # a run: block is indented, `<<-` strips tabs: compare the stripped line
                closers.pop(0)
            continue
        out.append(line)
        closers = _heredoc_closers(line)
    return out


def unsourced_retry_uses(text: str, yaml: bool) -> list[int]:
    """Line numbers of the first retry call in each script unit that never sources retry.sh (exit 127 at run time).

    A unit is a whole `.sh` file, or one `run:` step of a workflow or action (each step is a fresh shell)."""
    units = run_blocks(text) if yaml else [(0, text.splitlines())]
    found = []
    for start, unit in units:
        lines = _outside_heredocs(unit)
        hits = [n for n, line in enumerate(lines) if _USES_RETRY.search(_mask(line))]
        if hits and not _SOURCES_RETRY.search("\n".join(lines)):
            found.append(start + hits[0] + 1)
    return found


def _script_view(path: Path, text: str) -> str:
    """The shell of a CI file: the `run:` scripts of a workflow or action file, the whole of a `.sh` file."""
    return "\n".join(run_script_lines(text)) if path.suffix in _YAML_SUFFIXES else text


def _yaml_files() -> list[Path]:
    """Every workflow and composite-action YAML file."""
    found: list[Path] = []
    for tree in (_ROOT / ".github" / "workflows", _ROOT / ".github" / "actions"):
        for folder, _dirs, names in os.walk(tree):
            found += [Path(folder) / name for name in names if Path(name).suffix in _YAML_SUFFIXES]
    return found


def _script_index() -> dict[str, list[Path]]:
    """Every `.sh` file under `_SCRIPT_INDEX_TREES`, by file name."""
    index: dict[str, list[Path]] = {}
    for tree in _SCRIPT_INDEX_TREES:
        for folder, dirs, names in os.walk(_ROOT / tree):
            dirs[:] = [d for d in dirs if d != "node_modules"]
            for name in names:
                if name.endswith(".sh"):
                    index.setdefault(name, []).append(Path(folder) / name)
    return index


def _invoked_scripts() -> set[Path]:
    """The `.sh` files named in a workflow or action `run:` step (comment lines aside), resolved to repo files.

    `$GITHUB_WORKSPACE/`, `./` and `../` prefixes are stripped; a path that is no repo file falls back to every
    indexed script of that file name."""
    index: dict[str, list[Path]] = _script_index()
    found: set[Path] = set()
    for yaml_path in _yaml_files():
        run_text = "\n".join(run_script_lines(yaml_path.read_text(encoding="utf-8")))
        for code in code_lines(run_text, name="run.sh"):
            for token in _SH_TOKEN.findall(code.text):
                rel = re.sub(r"^(?:\.{1,2}/|/)+", "", posixpath.normpath(re.sub(r"^\$\w+/", "", token)))
                if (_ROOT / rel).is_file():
                    found.add(_ROOT / rel)
                else:
                    found.update(index.get(posixpath.basename(rel), []))
    return found


def _ci_files() -> list[Path]:
    """Every workflow, composite-action and CI-script file the guard reads."""
    found: set[Path] = set(_yaml_files()) | _invoked_scripts()
    for tree in _SCANNED_TREES:
        suffixes = _SUFFIXES.get(tree, _CI_SCRIPT_SUFFIXES)
        for folder, _dirs, names in os.walk(_ROOT.joinpath(*tree)):
            found.update(Path(folder) / name for name in names if Path(name).suffix in suffixes)
    # retry.sh DEFINES retry_gh and so contains the one `gh "$@"`; it is the wrapper, not a caller.
    return sorted(path for path in found if path.relative_to(_ROOT).as_posix() != _RETRY_LIB)


def _scan_repo() -> tuple[list[str], int, list[str]]:
    """(bare-call violations as `path:line: text`, count of wrapped or excused calls, unsourced retry uses)."""
    violations: list[str] = []
    unsourced: list[str] = []
    covered = 0
    for path in _ci_files():
        text, name = path.read_text(encoding="utf-8"), path.relative_to(_ROOT).as_posix()
        bare, ok = bare_gh_calls(_script_view(path, text))
        covered += ok
        violations += [f"{name}:{number}: {line}" for number, line in bare]
        unsourced += [f"{name}:{n}" for n in unsourced_retry_uses(text, path.suffix in _YAML_SUFFIXES)]
    return violations, covered, unsourced


def test_every_gh_call_in_ci_goes_through_retry_gh_or_says_why_not() -> None:
    violations, covered, _unsourced = _scan_repo()
    assert not violations, (
        "a bare `gh` call fails the job on one GitHub 502 (#22828). Use `retry_gh <subcommand> ...` after "
        'source "$GITHUB_WORKSPACE/scripts/lib/retry.sh" (the job must check out scripts/lib), or, for a call '
        "that is not safe to repeat, add `# gh-no-retry: <reason>` on the same or the previous line:\n"
        + "\n".join(violations)
    )
    assert covered >= 20, f"only {covered} wrapped gh calls seen: the scan looks at nothing (instrument check)"


def test_every_script_that_calls_a_retry_helper_sources_retry_sh() -> None:
    """Each `run:` step is a fresh shell: a `retry_gh` without `source .../retry.sh` in the same step exits 127."""
    _violations, _covered, unsourced = _scan_repo()
    message = "calls a retry helper without sourcing scripts/lib/retry.sh in the same script or step:\n"
    assert not unsourced, message + "\n".join(unsourced)


def test_the_scan_reads_the_trees_it_claims_to() -> None:
    names = {path.relative_to(_ROOT).as_posix() for path in _ci_files()}
    assert len(names) >= 40, f"only {len(names)} CI files scanned"
    assert "pipeline-scripts/check_codeql_alert_ceiling.sh" in names, "derived from _gate-code-quality.yml"
    assert "pipeline-scripts/pr-queue-open-list.sh" in names, "derived from pr-queue-gate.yml"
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
    assert "GH_RATE_LIMITED_ERE=" in text
    body = re.search(r"^retry_gh\(\) \{\n(.*?)^\}$", text, re.M | re.S)
    assert body, "retry_gh is not defined in retry.sh"
    call = (
        r'^\s*RETRY_RATE_LIMITED_ERE="\$\{GH_RATE_LIMITED_ERE\}" retry_transient .* "\$\{GH_TRANSIENT_ERE\}" gh "\$@"$'
    )
    assert re.search(call, body.group(1), re.M)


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


_PLANTED_FLAG_FIRST = "  gh -R x/y pr view 1\n  gh --repo x/y api repos/x/y\n"
_PLANTED_SPLIT_AFTER_GH = "  gh \\\n    pr list\n"
_PLANTED_WRAPPED_SPLIT = "  retry_gh \\\n    pr list\n"
_PLANTED_APOSTROPHE = "  echo it's; gh api repos/x/y\n"
_PLANTED_WRAPPED_PR_CREATE = '  retry_gh_pr_create "$BRANCH" --base main\n'
_PLANTED_YAML = (
    "steps:\n"
    "  - name: Every gh call goes through retry_gh\n"
    "    description: gh pr list is prose here\n"
    "    run: |\n"
    "      gh pr list\n"
    "  - name: gh api inline\n"
    "    run: gh pr view 1\n"
    "    env:\n"
    "      X: gh pr list\n"
    "  - run: 'gh api repos/x/y'\n"
)
_PLANTED_YAML_STEPS = (
    "steps:\n"
    "  - run: |\n"
    '      source "$GITHUB_WORKSPACE/scripts/lib/retry.sh"\n'
    "      retry_gh pr list\n"
    "  - run: |\n"
    "      retry_gh pr view 1\n"
    "  - run: |\n"
    "      # retry_gh is only named in a comment\n"
    '      echo "retry_gh"\n'
)


def test_self_test_a_flag_before_the_subcommand_is_flagged() -> None:
    assert [n for n, _t in bare_gh_calls(_PLANTED_FLAG_FIRST)[0]] == [1, 2]


def test_self_test_a_subcommand_on_the_next_line_is_flagged_or_wrapped() -> None:
    assert [n for n, _t in bare_gh_calls(_PLANTED_SPLIT_AFTER_GH)[0]] == [1]
    assert bare_gh_calls(_PLANTED_WRAPPED_SPLIT) == ([], 1)
    assert bare_gh_calls(_PLANTED_WRAPPED_PR_CREATE) == ([], 1)


def test_self_test_a_lone_apostrophe_does_not_hide_the_rest_of_the_line() -> None:
    assert len(bare_gh_calls(_PLANTED_APOSTROPHE)[0]) == 1


def test_self_test_only_run_scripts_of_a_yaml_file_are_shell() -> None:
    shell = "\n".join(run_script_lines(_PLANTED_YAML))
    # `name:`, `description:` and `env:` prose (lines 2, 3, 6, 9) is not shell; the three `run:` forms are.
    assert [n for n, _t in bare_gh_calls(shell)[0]] == [5, 7, 10]


def test_self_test_a_retry_call_without_a_source_in_its_own_step_is_flagged() -> None:
    assert unsourced_retry_uses(_PLANTED_YAML_STEPS, yaml=True) == [6]
    assert unsourced_retry_uses(_PLANTED_YAML_STEPS.split("  - run: |\n      retry_gh pr view 1")[0], yaml=True) == []
    assert unsourced_retry_uses("retry_gh pr list\n", yaml=False) == [1]
    assert unsourced_retry_uses('source "$(dirname "$0")/../lib/retry.sh"\nretry_gh pr list\n', yaml=False) == []


_PLANTED_QUOTED_MARKER = '  echo "# gh-no-retry: example"; gh pr list\n'
_PLANTED_QUOTED_MARKER_PREVIOUS = '  echo "# gh-no-retry: example"\n  gh pr list\n'


def test_self_test_a_marker_inside_a_string_is_not_an_exemption() -> None:
    """Negative control: the marker text in a string literal excuses nothing; a real comment (above) still does."""
    assert len(bare_gh_calls(_PLANTED_QUOTED_MARKER)[0]) == 1
    assert len(bare_gh_calls(_PLANTED_QUOTED_MARKER_PREVIOUS)[0]) == 1
    assert bare_gh_calls(_PLANTED_EXCUSED_SAME_LINE) == ([], 1)


_PLANTED_HEREDOC_SOURCE = "cat <<'TEXT'\nsource scripts/lib/retry.sh\nTEXT\nretry_gh pr list\n"
_PLANTED_HEREDOC_THEN_SOURCE = "cat <<-EOF\n\tdata\n\tEOF\nsource scripts/lib/retry.sh\nretry_gh pr list\n"
_PLANTED_HERESTRING_SOURCE = 'cat <<< "x"\nsource scripts/lib/retry.sh\nretry_gh pr list\n'


def test_self_test_a_source_line_inside_a_heredoc_is_data_not_a_source() -> None:
    """Contrast pair: the heredoc body never sources the helper (exit 127); a real source after it does."""
    assert unsourced_retry_uses(_PLANTED_HEREDOC_SOURCE, yaml=False) == [4]
    assert unsourced_retry_uses(_PLANTED_HEREDOC_THEN_SOURCE, yaml=False) == []
    assert unsourced_retry_uses(_PLANTED_HERESTRING_SOURCE, yaml=False) == []


_PLANTED_ARITHMETIC_SHIFT = "x=$((1<<2))\nsource scripts/lib/retry.sh\nretry_gh pr list\n"
_PLANTED_TWO_HEREDOCS = "cat <<A <<'B'\na\nA\nsource scripts/lib/retry.sh\nB\nretry_gh pr list\n"


def test_self_test_a_shift_inside_arithmetic_opens_no_heredoc() -> None:
    """Contrast pair: `$((1<<2))` is arithmetic, so the real source after it counts; a real heredoc still hides one."""
    assert unsourced_retry_uses(_PLANTED_ARITHMETIC_SHIFT, yaml=False) == []
    assert unsourced_retry_uses(_PLANTED_HEREDOC_SOURCE, yaml=False) == [4]


def test_self_test_nested_arithmetic_and_let_open_no_heredoc() -> None:
    """Nested parentheses, a bare `((...))` and `let` are arithmetic: the source after each still counts."""
    for opener in ("x=$(( (1<<2) + (3*(4)) ))", "((x<<2))", "let 'y = 1 << 3'"):
        assert unsourced_retry_uses(f"{opener}\nsource scripts/lib/retry.sh\nretry_gh pr list\n", yaml=False) == []


def test_self_test_every_heredoc_on_a_line_is_read_in_order() -> None:
    """Both bodies of `cat <<A <<'B'` are data: the source line inside B is not a source, so the call is unsourced."""
    assert unsourced_retry_uses(_PLANTED_TWO_HEREDOCS, yaml=False) == [6]
