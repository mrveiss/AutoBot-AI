# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A Python script a workflow runs calls `gh` through `run_gh`, never bare (#22830).

Sibling of `gh_calls_go_through_retry_test.py` (#22828), which reads the shell side. `scripts/lib/gh_retry.py`
(`run_gh`) is the Python form of `retry_gh`; one GitHub 502 on a bare `subprocess.run(["gh", ...])` fails the job
or, for a listing, changes what the script reads.

Scanned: every `.py` a workflow or composite action runs (`python3 path/to/script.py`), the local modules those
import, and the developer-run scripts in `_ALSO_SCANNED`. Found by AST, not by text: a `gh` command is a list or
tuple display whose first element is the string "gh" (also inside `*("gh", ...)`), or a string "gh ..." handed to
a `subprocess` / `os` call. `scripts/lib/gh_retry.py` itself is the one place that builds the command.

Known blind spots (a script reached only these ways is not scanned): `python3 -c ...`, a heredoc fed to python,
a direct shebang run (`./script.py`), a command built as `["env", "gh", ...]`, and a path from `shutil.which`.
"""

from __future__ import annotations

import ast
import re

from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import code_lines

_ROOT = repo_root()
_WORKFLOW_TREES = ((".github", "workflows"), (".github", "actions"))
_MODULE_DIRS = (("scripts", "lib"), ("pipeline-scripts",), ("scripts",))
_HELPER = ("scripts", "lib", "gh_retry.py")
#: Developer-run (not reached from a workflow) but held to the same rule, as the issue lists them.
_ALSO_SCANNED = (("scripts", "pr_required_gate.py"), ("scripts", "post_health_check.py"))
#: Where a `python`/`python3` command starts; its arguments are then read word by word (`_script_arg`), not by a
#: repeated flag group, which backtracks exponentially (CodeQL py/redos).
_PYTHON_RUN = re.compile(r"\bpython3?\s+")
_SCRIPT_PATH = re.compile(r"[\"']?([\w$./{}-]+\.py)\b")
_SHELL_GH = re.compile(r"^\s*gh(\s|$)")
_SUBPROCESS_FUNCS = {"run", "check_output", "check_call", "call", "Popen", "getoutput", "getstatusoutput", "system"}


def _is_gh(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == "gh"


def _is_process_call(node: ast.Call) -> bool:
    func = node.func
    return isinstance(func, ast.Attribute) and func.attr in _SUBPROCESS_FUNCS


def _is_gh_string(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and bool(_SHELL_GH.match(node.value))


def bare_gh_calls(source: str) -> list[int]:
    """Line numbers of the `gh` commands *source* builds itself instead of handing to `run_gh`."""
    lines = []
    for node in ast.walk(parse_cache.parse(source)):
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts and _is_gh(node.elts[0]):
            lines.append(node.lineno)
        elif isinstance(node, ast.Call) and _is_process_call(node) and node.args and _is_gh_string(node.args[0]):
            lines.append(node.lineno)
    return sorted(set(lines))


def _workflow_texts() -> list[str]:
    texts = []
    for tree in _WORKFLOW_TREES:
        for path in sorted(_ROOT.joinpath(*tree).rglob("*")):
            if path.suffix in {".yml", ".yaml"}:
                texts.append(path.read_text(encoding="utf-8"))
    return texts


def _script_arg(arguments: str) -> str | None:
    """The first non-flag word of a python command's *arguments*, when it names a `.py` file (`-u` etc. skipped)."""
    for word in arguments.split():
        if not word.startswith("-"):
            found = _SCRIPT_PATH.match(word)
            return found.group(1) if found else None
    return None


def run_scripts(workflow_text: str) -> set[str]:
    """Repo-relative `.py` paths a workflow text runs as `python3 <path>`, comments ignored."""
    found = set()
    for code in code_lines(workflow_text, name="run.sh", strip_trailing=True):
        scripts = (_script_arg(code.text[start.end() :]) for start in _PYTHON_RUN.finditer(code.text))
        for token in filter(None, scripts):
            relative = token.replace("${GITHUB_WORKSPACE}/", "").replace("$GITHUB_WORKSPACE/", "").removeprefix("./")
            if (_ROOT / relative).is_file():
                found.add(relative)
    return found


def imported_modules(source: str) -> set[str]:
    """Top-level names a module imports (`import a.b`, `from a import b` -> a)."""
    names = set()
    for node in ast.walk(parse_cache.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def _local_module(name: str) -> str | None:
    for folder in _MODULE_DIRS:
        candidate = _ROOT.joinpath(*folder, f"{name}.py")
        if candidate.is_file():
            return candidate.relative_to(_ROOT).as_posix()
    return None


def _closure(start: set[str]) -> set[str]:
    """*start* plus every local module its members import, transitively."""
    seen, todo = set(), sorted(start)
    while todo:
        relative = todo.pop()
        if relative in seen:
            continue
        seen.add(relative)
        source = (_ROOT / relative).read_text(encoding="utf-8")
        todo += [m for m in map(_local_module, imported_modules(source)) if m and m not in seen]
    return seen


def scanned_scripts() -> set[str]:
    reached: set[str] = set()
    for text in _workflow_texts():
        reached |= run_scripts(text)
    reached |= {"/".join(path) for path in _ALSO_SCANNED}
    return _closure(reached) - {"/".join(_HELPER)}


def test_every_workflow_run_python_script_calls_gh_through_run_gh() -> None:
    violations = []
    for relative in sorted(scanned_scripts()):
        source = (_ROOT / relative).read_text(encoding="utf-8")
        violations += [f"{relative}:{line}" for line in bare_gh_calls(source)]
    assert not violations, (
        "a bare `gh` subprocess call fails the job on one GitHub 502 (#22830). Use "
        "`run_gh([...])` from scripts/lib/gh_retry.py (a non-idempotent call passes `landed=`):\n"
        + "\n".join(violations)
    )


def test_the_scan_reads_the_scripts_it_claims_to() -> None:
    names = scanned_scripts()
    assert len(names) >= 6, f"only {len(names)} scripts scanned: the scan looks at nothing (instrument check)"
    for expected in (
        "scripts/validate_pr_body.py",  # run from pr-template-check.yml
        "pipeline-scripts/audit_unwired_trackers.py",  # run from unwired-tracker-audit.yml
        "pipeline-scripts/audit_issue_lookup.py",  # imported by the one above
        "scripts/lib/check_run_status.py",  # imported by ci_red_cause.py, run from ci-dispatch-watchdog.yml
    ):
        assert expected in names, f"{expected} is not scanned"


def test_the_helper_is_the_one_place_that_builds_the_command() -> None:
    assert bare_gh_calls(_ROOT.joinpath(*_HELPER).read_text(encoding="utf-8")), "the helper no longer builds `gh`"


# Self-test: planted sources prove the detector flags what it must and passes what it must.
def test_self_test_a_bare_subprocess_call_is_flagged() -> None:
    assert bare_gh_calls('import subprocess\nsubprocess.run(["gh", "pr", "view"], check=True)\n') == [2]
    assert bare_gh_calls('import subprocess\nsubprocess.check_output(["gh", "api", "x"])\n') == [2]


def test_self_test_a_command_built_elsewhere_is_flagged() -> None:
    assert bare_gh_calls('CMD = [*("gh", "issue", "list"), "--limit", "1"]\n') == [1]
    assert bare_gh_calls('def f(*a):\n    return ["gh", *a]\n') == [2]


def test_self_test_a_shell_string_is_flagged() -> None:
    assert bare_gh_calls('import subprocess\nsubprocess.run("gh issue list", shell=True)\n') == [2]


def test_self_test_a_call_through_the_helper_passes() -> None:
    assert bare_gh_calls('from gh_retry import run_gh\nrun_gh(["pr", "view", "1"])\n') == []
    assert bare_gh_calls('run_gh(["issue", "create"], landed=check)\n') == []


def test_self_test_other_uses_of_the_word_are_not_calls() -> None:
    assert bare_gh_calls('print("gh is the GitHub CLI")\nx = ["git", "status"]\nlog("gh issue list failed")\n') == []


def test_self_test_a_workflow_python_step_is_found() -> None:
    text = (
        "      - run: |\n"
        "          python3 pipeline-scripts/audit_unwired_trackers.py --json\n"
        "          # python3 scripts/x.py\n"
    )
    assert run_scripts(text) == {"pipeline-scripts/audit_unwired_trackers.py"}
    quoted = 'run: python3 "$GITHUB_WORKSPACE/scripts/validate_pr_body.py"\n'
    assert run_scripts(quoted) == {"scripts/validate_pr_body.py"}
    assert run_scripts("run: python3 'scripts/validate_pr_body.py'\n") == {"scripts/validate_pr_body.py"}
    assert run_scripts("run: python3 -m pytest scripts/validate_pr_body_test.py\n") == set()
    two = "run: python3 -u -B scripts/validate_pr_body.py && python pipeline-scripts/audit_unwired_trackers.py\n"
    assert run_scripts(two) == {"scripts/validate_pr_body.py", "pipeline-scripts/audit_unwired_trackers.py"}
