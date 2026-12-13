#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""ONE home for "which tests does this pull request's own change call for" (#23083).

``pr-precheck.yml`` runs the tests this selects on a GitHub-hosted runner before a pull request joins a landing stack,
so the PR's own defects surface in minutes instead of after a 30 to 60 minute stack run. dev-skills' ``stack-land``
makes the same selection for its host-side ``--precheck-targeted`` (its ``targeted_candidates`` and ``GUARD_TESTS``);
the rules below mirror those and this file is the in-repo copy of record for the workflow.

Selection (stdlib only, so a bare interpreter can run it):

* Python: a changed test file (``*_test.py`` or ``test_*.py``) is selected; a changed source ``.py`` selects the
  siblings ``<stem>_test.py`` and ``test_<name>.py`` beside it and under a ``tests/`` directory beside it; a changed
  path matching a ``GUARD_TESTS`` pattern selects that guard test. A candidate that is not a file is dropped
  (a deleted file has nothing to run).
* Importers (#23083): most backend tests live by topic (``autobot-backend/tests/``), not beside their source, so a
  changed source module also selects every test file that imports it (``import <mod>``, ``from <mod> import ...`` or
  ``from <pkg> import <name>``). The module's dotted name is resolved against the ``pythonpath`` roots of
  ``pytest.ini``. The list is never truncated; the job's time bound is the limit.
* Frontend: for each package, the changed code files under it (relative to the package) plus the changed shared-kit
  files (``libs/autobot-ui``, absolute, since both packages resolve ``@autobot/ui`` to it). The workflow runs
  ``vitest related --run`` on them, exactly as ci.yml's ``frontend-related-specs`` does: a changed spec runs itself,
  a changed source runs the specs that import it.

Subcommands: ``select`` (changed files -> selection JSON) and ``verdict`` (selection + run outputs -> the
``pr-precheck-result`` JSON, verdict ``pass`` | ``fail`` | ``conflict`` | ``nothing-to-check`` | ``too-broad``).
An empty selection is ``nothing-to-check`` and one over a pytest session's cap (``PR_PRECHECK_MAX_TESTS``,
``PR_PRECHECK_MAX_SLM_TESTS``) is ``too-broad`` (that part does not run): both
said loudly, neither a pass.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from autobot_shared.testfile_names import is_test_filename  # noqa: E402  # the one test-file rule (#21078)
from tools.lint._comment_syntax import strip_trailing_comment  # noqa: E402  # the one comment stripper (#17941)

#: The two frontend packages, by directory.
FRONTEND_PACKAGES = ("autobot-frontend", "autobot-slm-frontend")
#: The shared UI kit both packages resolve ``@autobot/ui`` to.
KIT_DIR = "libs/autobot-ui"
FRONTEND_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue")
#: The SLM backend collides on package names with autobot-backend, so it runs in its own pytest session (#13084).
SLM_BACKEND_DIR = "autobot-slm-backend"
#: Same rows as stack-land's GUARD_TESTS: (changed-path pattern, guard test it selects).
GUARD_TESTS = (
    ("pipeline-scripts/preboard_guard_lane_skips.py", "repo_tests/preboard_guard_lane_21359_test.py"),
    ("*_test.py", "repo_tests/preboard_guard_lane_21359_test.py"),
)
#: The most test files each pytest session may name (env-backed, #23083): the backend session and the SLM session have
#: budgets of their own. Over its cap that part is NOT run and the verdict is ``too-broad`` (a hub module, such as
#: a config or auth helper, selects hundreds of tests, which no pre-check bounded to minutes can run). The frontend
#: selection is independent and still runs. Read at ``select`` time by ``env_cap``, so a malformed value is a loud
#: ``select`` failure naming the variable, not a traceback at import.
ENV_MAX_TESTS, DEFAULT_MAX_TESTS = "PR_PRECHECK_MAX_TESTS", 150
ENV_MAX_SLM_TESTS, DEFAULT_MAX_SLM_TESTS = "PR_PRECHECK_MAX_SLM_TESTS", 40
FAILED_LINE = re.compile(r"^(?:FAILED|ERROR) (\S+)")


def env_cap(name: str, default: int) -> int:
    """A positive integer from the environment variable ``name``; a malformed value raises ``ValueError`` naming it."""
    raw = os.environ.get(name, str(default))
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        raise ValueError(f"{name} must be a positive integer, got {raw!r}")
    return value


def is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return is_test_filename(name, include_js=False, include_conftest=False)


def sibling_tests(path: str) -> List[str]:
    """Candidate test files of one changed source ``.py``: beside it and under a ``tests/`` beside it."""
    directory, _, name = path.rpartition("/")
    prefix = directory + "/" if directory else ""
    stem = name[:-3]
    out: List[str] = []
    for base in (prefix, prefix + "tests/"):
        out += [f"{base}{stem}_test.py", f"{base}test_{name}"]
    return out


def python_candidates(changed: Iterable[str]) -> List[str]:
    """Changed paths -> ordered, de-duplicated candidate test files (existence is checked by the caller)."""
    out: List[str] = []
    for path in changed:
        if is_test_file(path):
            out.append(path)
        elif path.endswith(".py"):
            out += sibling_tests(path)
        out += [test for pattern, test in GUARD_TESTS if fnmatch.fnmatch(path, pattern)]
    return list(dict.fromkeys(out))


def frontend_targets(changed: Sequence[str], root: str) -> Dict[str, List[str]]:
    """``{package: [file, ...]}`` for ``vitest related``: the package's own files relative to it, then kit files."""
    kit = [f"{root}/{p}" for p in changed if p.startswith(KIT_DIR + "/") and p.endswith(FRONTEND_EXTENSIONS)]
    out: Dict[str, List[str]] = {}
    for package in FRONTEND_PACKAGES:
        prefix = package + "/"
        own = [p[len(prefix) :] for p in changed if p.startswith(prefix) and p.endswith(FRONTEND_EXTENSIONS)]
        if own or kit:
            out[package] = own + kit
    return out


def select_tests(
    changed: Sequence[str],
    exists: Callable[[str], bool],
    root: str = "",
    tests: Optional[Mapping[str, str]] = None,
    roots: Sequence[str] = (".",),
    cap: int = DEFAULT_MAX_TESTS,
    slm_cap: int = DEFAULT_MAX_SLM_TESTS,
) -> Dict[str, object]:
    """The selection for a list of changed paths. ``exists`` answers whether a repo-relative path is a file.

    ``tests`` maps every test file's path to its text (enables the importers rule); ``roots`` are pytest's pythonpath.
    A pytest part (backend, SLM) over its cap is dropped and recorded in ``too_broad`` with its count and cap; the list
    is never cut and the frontend selection is unaffected.
    """
    found = python_candidates(changed) + (importer_tests(changed, tests, roots) if tests else [])
    parts = split_python([p for p in dict.fromkeys(found) if exists(p)])
    over = {k: {"count": len(parts[k]), "cap": c} for k, c in (("backend", cap), ("slm", slm_cap)) if len(parts[k]) > c}
    python = [p for kind in ("backend", "slm") if kind not in over for p in parts[kind]]
    selection: Dict[str, object] = {"python": python, "frontend": frontend_targets(changed, root)}
    if over:
        selection["too_broad"] = over
    return selection


_IMPORT_FROM = re.compile(r"^\s*from\s+([A-Za-z_][\w.]*)\s+import\s+(.*)$")
_IMPORT_PLAIN = re.compile(r"^\s*import\s+([A-Za-z_][\w.\s,]*)")


def pythonpath_roots(ini_text: str) -> List[str]:
    """The ``pythonpath`` entries of a pytest.ini (what makes a module importable as a dotted name)."""
    match = re.search(r"^pythonpath\s*=\s*(.*)$", ini_text, re.MULTILINE)
    return match.group(1).split() if match else ["."]


def module_names(path: str, roots: Sequence[str]) -> List[str]:
    """Dotted import names of a source file, one per pythonpath root that contains it."""
    out: List[str] = []
    for root in roots:
        rel = path if root == "." else path[len(root) + 1 :] if path.startswith(root + "/") else ""
        parts = rel[:-3].split("/") if rel.endswith(".py") else []
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        if parts and all(part.isidentifier() for part in parts):
            out.append(".".join(parts))
    return out


def _joined(text: str) -> str:
    """Join a parenthesised ``from x import (\\n a,\\n b)`` block and backslash continuations onto one line."""
    text = text.replace("\\\n", " ")

    def one(match: "re.Match[str]") -> str:
        body = " ".join(strip_trailing_comment(line, ("#",)) for line in match.group(2).split("\n"))
        return match.group(1) + body + ")"

    return re.sub(r"(^[ \t]*from\s+[\w.]+\s+import\s*\()([^)]*)\)", one, text, flags=re.MULTILINE)


def _from_names(rest: str) -> List[str]:
    """Names of a ``from m import <rest>``: the token before any ``as``, so ``d as e`` yields ``d`` only."""
    parts = re.split(r"[,()]", strip_trailing_comment(rest, ("#",)))
    return [t[0] for t in (part.split() for part in parts) if t and t[0].isidentifier()]


def imported_names(text: str) -> Set[str]:
    """Every module a file imports, plus ``<pkg>.<name>`` for each name of a ``from <pkg> import <name>``."""
    out: Set[str] = set()
    for line in _joined(text).splitlines():
        found = _IMPORT_FROM.match(line)
        if found:
            module, rest = found.groups()
            out.add(module)
            out.update(f"{module}.{n}" for n in _from_names(rest))
            continue
        plain = _IMPORT_PLAIN.match(line)
        if plain:
            out.update(part.split()[0] for part in plain.group(1).split(",") if part.split())
    return out


def _scope(path: str) -> str:
    """Which import namespace a path lives in: the two backends collide on ``api``/``services`` (#13084)."""
    if path.startswith(SLM_BACKEND_DIR + "/"):
        return "slm"
    return "backend" if path.startswith("autobot-backend/") else "shared"


def importer_tests(changed: Iterable[str], tests: Mapping[str, str], roots: Sequence[str]) -> List[str]:
    """Test files importing a changed source module; sorted, never truncated.

    SLM tests match only SLM and shared module names, every other test only backend and shared ones, so a changed
    ``autobot-backend/services/x.py`` never selects an SLM test importing its own ``services.x`` (nor the reverse).
    ``roots`` should include the SLM root (pytest.ini's ``pythonpath`` omits it).
    """
    sources = [p for p in changed if p.endswith(".py") and not is_test_file(p)]
    names: Dict[str, Set[str]] = {"slm": set(), "backend": set(), "shared": set()}
    for path in sources:
        names[_scope(path)].update(module_names(path, roots))
    wanted = {"slm": names["slm"] | names["shared"], "backend": names["backend"] | names["shared"]}
    return sorted(
        path
        for path, text in tests.items()
        if path not in set(changed) and wanted["slm" if _scope(path) == "slm" else "backend"] & imported_names(text)
    )


def split_python(python: Sequence[str]) -> Dict[str, List[str]]:
    """``{"backend": [...], "slm": [...]}``: the SLM backend's tests run in a session of their own."""
    slm = [p for p in python if p.startswith(SLM_BACKEND_DIR + "/")]
    return {"backend": [p for p in python if p not in slm], "slm": slm}


def is_empty(selection: Dict[str, object]) -> bool:
    return not selection["python"] and not selection["frontend"]


def pytest_failures(log: str) -> List[str]:
    """Node ids of the ``FAILED``/``ERROR`` lines of a ``-rfE`` pytest summary."""
    return [m.group(1) for line in log.splitlines() for m in [FAILED_LINE.match(line)] if m]


def _repo_relative(path: str, package: str) -> str:
    """``/runner/work/repo/<package>/src/a.test.ts`` -> ``<package>/src/a.test.ts``."""
    marker = f"/{package}/"
    return package + "/" + path.split(marker, 1)[1] if marker in path else path


def vitest_failures(report: dict, package: str) -> List[str]:
    """Node ids of a vitest JSON report: a failed assertion, or a file that failed to load (no assertions)."""
    out: List[str] = []
    for file in report.get("testResults", []):
        name = _repo_relative(Path(file.get("name", "")).as_posix(), package)
        failed = [a for a in file.get("assertionResults", []) if a.get("status") == "failed"]
        out += [f"{name}::{a.get('fullName') or a.get('title', '?')}" for a in failed]
        if file.get("status") == "failed" and not failed:
            out.append(name)
    return out


#: The merge ref states the workflow reports: tested (``ok``); ``mergeable == false`` (``conflict``: the pull request
#: does not merge onto main); a merge ref whose second parent is not the pinned head (``stale``: refused, never tested);
#: no usable ref although mergeable was not false (``infra``: GitHub or the fetch, not the pull request).
MERGE_STATES = ("ok", "conflict", "stale", "infra")
MERGE_FAILED = {"conflict": "merge: conflict", "stale": "merge: stale", "infra": "merge: ref unavailable"}
#: The verdicts that leave the job green. ``nothing-to-check`` (nothing was selected, or everything was deselected so
#: nothing ran) and ``too-broad`` (a pytest session's selection is over its cap, so that part did not run) are NOT a
#: pass: the pull request is UNCHECKED; a consumer must treat both so. ``fail`` and ``conflict`` fail the job.
GREEN_VERDICTS = ("pass", "nothing-to-check", "too-broad")
NO_TESTS_RAN = re.compile(r"\bno tests ran\b")
SUMMARY_LINE = re.compile(r"\bin \d+(\.\d+)?s\b")
RAN_SOMETHING = re.compile(r"\b\d+ (passed|failed|errors?)\b")
DESELECTED = re.compile(r"\b\d+ deselected\b")
FAILED_SETUP = ("failure", "cancelled")


def precheck_verdict(
    selection: Dict[str, object],
    failed: Sequence[str],
    broken_steps: Sequence[str],
    merge_state: str = "ok",
    nothing_ran: bool = False,
) -> str:
    if merge_state == "conflict":
        return "conflict"
    if failed or broken_steps or merge_state != "ok":
        return "fail"
    if selection.get("too_broad"):
        return "too-broad"
    return "nothing-to-check" if is_empty(selection) or nothing_ran else "pass"


def build_result(
    pr: str,
    head_sha: str,
    selection: Dict[str, object],
    failed: List[str],
    broken: List[str],
    merge_state: str = "ok",
    notes: Sequence[str] = (),
    steps: Optional[Dict[str, str]] = None,
    nothing_ran: bool = False,
) -> dict:
    """The ``pr-precheck-result`` document stack-land reads (dev-skills #178).

    A step that exited non-zero with no failing node id, or never reported, is named in ``failed`` (``<step>: exit
    <rc>``, ``<step>: did not run``), so a red run never reads as an empty failure list. ``notes`` hold facts that
    are not failures; ``steps`` maps each run step to its exit code (the frontend result among them, also when python
    was too broad). ``verdict`` is ``pass``, ``fail``, ``conflict``, ``nothing-to-check`` or ``too-broad`` (the last
    two are NOT a pass: unchecked).
    """
    if merge_state != "ok":
        broken = [MERGE_FAILED[merge_state]] + broken
    return {
        "pr": pr,
        "head_sha": head_sha,
        "selected": selection,
        "failed": failed + broken,
        "verdict": precheck_verdict(selection, failed, broken, merge_state, nothing_ran),
        "notes": list(notes),
        "steps": dict(steps or {}),
    }


def changed_files(base: str, head: str) -> List[str]:
    """Paths the pull request changes, three-dot from the merge base; deleted ones are excluded."""
    cmd = ["git", "diff", "--name-only", "--diff-filter=d", f"{base}...{head}"]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8").stdout
    return [line for line in out.splitlines() if line]


def load_tests() -> Dict[str, str]:
    """``{path: text}`` of every tracked test file in the checkout."""
    cmd = ["git", "ls-files", "*.py"]
    names = subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
    return {n: Path(n).read_text(encoding="utf-8", errors="replace") for n in names if is_test_file(n)}


def _read_log(path: Optional[str]) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace") if path and Path(path).is_file() else ""


def _read_json(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).is_file() else {}


def _labelled(items: Optional[Iterable[str]]) -> Dict[str, str]:
    """``["a=b", ...]`` -> ``{"a": "b"}`` (split on the first ``=``)."""
    return {k: v for k, _, v in (item.partition("=") for item in items or [])}


def cmd_select(args: argparse.Namespace) -> int:
    try:
        cap, slm_cap = env_cap(ENV_MAX_TESTS, DEFAULT_MAX_TESTS), env_cap(ENV_MAX_SLM_TESTS, DEFAULT_MAX_SLM_TESTS)
    except ValueError as error:
        sys.stdout.write(f"::error title=select::{error}\n")
        return 1
    changed = changed_files(args.base, args.head)
    ini = Path("pytest.ini")
    roots = pythonpath_roots(ini.read_text(encoding="utf-8")) if ini.is_file() else ["."]
    roots += [SLM_BACKEND_DIR] * (SLM_BACKEND_DIR not in roots)  # the SLM session's root; not on pytest.ini's path
    selection = select_tests(changed, lambda p: Path(p).is_file(), str(Path.cwd()), load_tests(), roots, cap, slm_cap)
    python: List[str] = selection["python"]  # type: ignore[assignment]
    Path(args.out).write_text(json.dumps(selection, indent=2) + "\n", encoding="utf-8")
    for kind, files in split_python(python).items():
        Path(f"{args.out}.{kind}.txt").write_text("".join(f"{f}\n" for f in files), encoding="utf-8")
    sys.stdout.write(f"{len(changed)} changed file(s); selected {len(python)} python test file(s)\n")
    sys.stdout.write(f"frontend packages: {sorted(selection['frontend'])}\n")  # type: ignore[call-overload]
    if selection.get("too_broad"):
        sys.stdout.write(f"TOO BROAD: {selection['too_broad']}; those parts do not run. NOT a pass: PR unchecked.\n")
    elif is_empty(selection):
        sys.stdout.write("NOTHING TO CHECK: no changed file selects a test. This is NOT a pass: the PR is unchecked.\n")
    return 0


def required_steps(selection: Dict[str, object]) -> List[str]:
    """Every run step a selection obliges: pytest per non-empty python group, vitest per frontend package."""
    parts = split_python(selection["python"])  # type: ignore[arg-type]
    steps = [f"pytest-{kind}" for kind in ("backend", "slm") if parts[kind]]
    return steps + [f"vitest-{pkg}" for pkg in selection["frontend"]]  # type: ignore[attr-defined]


def _all_deselected(log: str) -> bool:
    """pytest 9's final line when ``-m`` deselects all: ``1 deselected, 1 warning in 0.00s`` (no passed/failed)."""
    summary = [line for line in log.splitlines() if SUMMARY_LINE.search(line)]
    return bool(summary) and bool(DESELECTED.search(summary[-1])) and not RAN_SOMETHING.search(summary[-1])


def classify_step(step: str, code: str, log: str, ids: Sequence[str]) -> Tuple[Optional[str], Optional[str]]:
    """``(broken, note)`` of one step's exit code.

    Only the step's OWN failing ids explain an exit 1. Exit 5 is tolerated only when pytest printed "no tests ran" or a
    final summary that deselected everything (``N deselected ... in Ts`` with no passed/failed/error count)
    (the same rule as scripts/ci/pytest_crash_gate.sh's bare-exit-5 case, #23050, minus its xdist-crash scan: this
    session has no xdist). A bare exit 5 is an unexplained failure.
    """
    if code == "0":
        return None, None
    if step.startswith("pytest") and code == "5" and (NO_TESTS_RAN.search(log) or _all_deselected(log)):
        what = "every selected test was deselected by -m" if DESELECTED.search(log) else "pytest ran no tests"
        return None, f"{step}: {what}"
    if code == "1" and ids:
        return None, None
    return f"{step}: exit {code}", None


def step_problems(
    selection: Dict[str, object], rcs: Dict[str, str], logs: Dict[str, str], ids: Dict[str, List[str]]
) -> Tuple[List[str], List[str], Set[str]]:
    """``(broken, notes, no_op)``: a required step with no exit code did not run (a vacuous green otherwise).

    ``no_op`` holds the steps that ran nothing (pytest deselected or collected nothing)."""
    broken = [f"{step}: did not run" for step in required_steps(selection) if step not in rcs]
    notes: List[str] = []
    no_op: Set[str] = set()
    for step, code in rcs.items():
        bad, note = classify_step(step, code, _read_log(logs.get(step)), ids.get(step, []))
        broken += [bad] if bad else []
        notes += [note] if note else []
        if note:
            no_op.add(step)
    return broken, notes, no_op


def cmd_verdict(args: argparse.Namespace) -> int:
    selection = _read_json(args.selection)
    missing = [] if selection or args.merge_state != "ok" else ["select: did not produce a selection"]
    selection = selection or {"python": [], "frontend": {}}
    logs = _labelled(args.pytest_log)
    ids = {step: pytest_failures(_read_log(path)) for step, path in logs.items()}
    for pkg, path in _labelled(args.vitest_json).items():
        ids[f"vitest-{pkg}"] = vitest_failures(_read_json(path), pkg)
    rcs = _labelled(args.rc)
    broken, notes, no_op = step_problems(selection, rcs, logs, ids)
    required = required_steps(selection)
    nothing_ran = bool(required) and all(step in no_op for step in required)
    broken = missing + broken
    broken += [f"setup {n}: {o}" for n, o in _labelled(args.setup_outcome).items() if o in FAILED_SETUP]
    failed = sorted({i for found in ids.values() for i in found})
    result = build_result(args.pr, args.head_sha, selection, failed, broken, args.merge_state, notes, rcs, nothing_ran)
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(f"verdict: {result['verdict']}; failed: {len(result['failed'])}\n")
    return 0 if result["verdict"] in GREEN_VERDICTS else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sel = sub.add_parser("select", help="changed files -> selection JSON (+ .backend.txt / .slm.txt lists)")
    sel.add_argument("--base", required=True)
    sel.add_argument("--head", required=True)
    sel.add_argument("--out", required=True)
    sel.set_defaults(func=cmd_select)
    ver = sub.add_parser("verdict", help="selection + run outputs -> pr-precheck-result JSON; exit 1 when red")
    ver.add_argument("--pr", required=True)
    ver.add_argument("--head-sha", required=True)
    ver.add_argument("--selection", required=True)
    ver.add_argument("--out", required=True)
    ver.add_argument("--pytest-log", action="append", help="<step>=<log path>, step pytest-backend / pytest-slm")
    ver.add_argument("--vitest-json", action="append", help="<package>=<report path>")
    ver.add_argument("--merge-state", choices=MERGE_STATES, default="ok")
    ver.add_argument("--rc", action="append", help="<step>=<exit code>; steps pytest-backend, pytest-slm, vitest-<pkg>")
    ver.add_argument("--setup-outcome", action="append", help="<name>=<steps.<id>.outcome>; failure means fail")
    ver.set_defaults(func=cmd_verdict)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
