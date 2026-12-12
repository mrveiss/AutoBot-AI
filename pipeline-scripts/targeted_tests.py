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
``pr-precheck-result`` JSON, verdict ``pass`` | ``fail`` | ``conflict`` | ``nothing-to-check``). An empty selection is
``nothing-to-check``, said loudly.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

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
FAILED_LINE = re.compile(r"^(?:FAILED|ERROR) (\S+)")


def is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.endswith(".py") and (name.endswith("_test.py") or name.startswith("test_"))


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


def select(
    changed: Sequence[str],
    exists: Callable[[str], bool],
    root: str = "",
    tests: Optional[Mapping[str, str]] = None,
    roots: Sequence[str] = (".",),
) -> Dict[str, object]:
    """The selection for a list of changed paths. ``exists`` answers whether a repo-relative path is a file.

    ``tests`` maps every test file's path to its text (enables the importers rule); ``roots`` are pytest's pythonpath.
    """
    found = python_candidates(changed) + (importer_tests(changed, tests, roots) if tests else [])
    python = [p for p in dict.fromkeys(found) if exists(p)]
    return {"python": python, "frontend": frontend_targets(changed, root)}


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


def imported_names(text: str) -> Set[str]:
    """Every module a file imports, plus ``<pkg>.<name>`` for each ``from <pkg> import <name>`` on the line."""
    out: Set[str] = set()
    for line in text.splitlines():
        found = _IMPORT_FROM.match(line)
        if found:
            module, rest = found.groups()
            out.add(module)
            out.update(f"{module}.{name}" for name in re.findall(r"[A-Za-z_]\w*", rest.split("#")[0]))
            continue
        plain = _IMPORT_PLAIN.match(line)
        if plain:
            out.update(part.split()[0] for part in plain.group(1).split(",") if part.split())
    return out


def importer_tests(changed: Iterable[str], tests: Mapping[str, str], roots: Sequence[str]) -> List[str]:
    """Test files importing a changed source module; sorted, never truncated."""
    modules = {m for p in changed if p.endswith(".py") and not is_test_file(p) for m in module_names(p, roots)}
    return sorted(path for path, text in tests.items() if path not in changed and modules & imported_names(text))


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
#: The verdicts that leave the job green. ``nothing-to-check`` is NOT a pass: nothing was selected, so the pull request
#: is UNCHECKED; a consumer must treat it as such. ``fail`` and ``conflict`` fail the job.
GREEN_VERDICTS = ("pass", "nothing-to-check")
NO_TESTS_RAN = re.compile(r"\bno tests ran\b")
DESELECTED = re.compile(r"\b\d+ deselected\b")
FAILED_SETUP = ("failure", "cancelled")


def verdict_of(
    selection: Dict[str, object], failed: Sequence[str], broken_steps: Sequence[str], merge_state: str = "ok"
) -> str:
    if merge_state == "conflict":
        return "conflict"
    if failed or broken_steps or merge_state != "ok":
        return "fail"
    return "nothing-to-check" if is_empty(selection) else "pass"


def build_result(
    pr: str,
    head_sha: str,
    selection: Dict[str, object],
    failed: List[str],
    broken: List[str],
    merge_state: str = "ok",
    notes: Sequence[str] = (),
) -> dict:
    """The ``pr-precheck-result`` document stack-land reads (dev-skills #178).

    A step that exited non-zero with no failing node id, or never reported, is named in ``failed`` (``<step>: exit
    <rc>``, ``<step>: did not run``), so a red run never reads as an empty failure list. ``notes`` hold facts that
    are not failures. ``verdict`` is ``pass``, ``fail``, ``conflict`` or ``nothing-to-check`` (NOT a pass: unchecked).
    """
    if merge_state != "ok":
        broken = [MERGE_FAILED[merge_state]] + broken
    return {
        "pr": pr,
        "head_sha": head_sha,
        "selected": selection,
        "failed": failed + broken,
        "verdict": verdict_of(selection, failed, broken, merge_state),
        "notes": list(notes),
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
    changed = changed_files(args.base, args.head)
    ini = Path("pytest.ini")
    roots = pythonpath_roots(ini.read_text(encoding="utf-8")) if ini.is_file() else ["."]
    selection = select(changed, lambda p: Path(p).is_file(), str(Path.cwd()), load_tests(), roots)
    python: List[str] = selection["python"]  # type: ignore[assignment]
    Path(args.out).write_text(json.dumps(selection, indent=2) + "\n", encoding="utf-8")
    for kind, files in split_python(python).items():
        Path(f"{args.out}.{kind}.txt").write_text("".join(f"{f}\n" for f in files), encoding="utf-8")
    sys.stdout.write(f"{len(changed)} changed file(s); selected {len(python)} python test file(s)\n")
    sys.stdout.write(f"frontend packages: {sorted(selection['frontend'])}\n")  # type: ignore[call-overload]
    if is_empty(selection):
        sys.stdout.write("NOTHING TO CHECK: no changed file selects a test. This is NOT a pass: the PR is unchecked.\n")
    return 0


def required_steps(selection: Dict[str, object]) -> List[str]:
    """Every run step a selection obliges: pytest per non-empty python group, vitest per frontend package."""
    parts = split_python(selection["python"])  # type: ignore[arg-type]
    steps = [f"pytest-{kind}" for kind in ("backend", "slm") if parts[kind]]
    return steps + [f"vitest-{pkg}" for pkg in selection["frontend"]]  # type: ignore[attr-defined]


def classify_step(step: str, code: str, log: str, ids: Sequence[str]) -> Tuple[Optional[str], Optional[str]]:
    """``(broken, note)`` of one step's exit code.

    Only the step's OWN failing ids explain an exit 1. Exit 5 is tolerated only when pytest printed "no tests ran"
    (the same rule as scripts/ci/pytest_crash_gate.sh's bare-exit-5 case, #23050, minus its xdist-crash scan: this
    session has no xdist). A bare exit 5 is an unexplained failure.
    """
    if code == "0":
        return None, None
    if step.startswith("pytest") and code == "5" and NO_TESTS_RAN.search(log):
        what = "every selected test was deselected by -m" if DESELECTED.search(log) else "pytest ran no tests"
        return None, f"{step}: {what}"
    if code == "1" and ids:
        return None, None
    return f"{step}: exit {code}", None


def step_problems(
    selection: Dict[str, object], rcs: Dict[str, str], logs: Dict[str, str], ids: Dict[str, List[str]]
) -> Tuple[List[str], List[str]]:
    """``(broken, notes)``: a required step with no exit code did not run (a vacuous green otherwise)."""
    broken = [f"{step}: did not run" for step in required_steps(selection) if step not in rcs]
    notes: List[str] = []
    for step, code in rcs.items():
        bad, note = classify_step(step, code, _read_log(logs.get(step)), ids.get(step, []))
        broken += [bad] if bad else []
        notes += [note] if note else []
    return broken, notes


def cmd_verdict(args: argparse.Namespace) -> int:
    selection = _read_json(args.selection) or {"python": [], "frontend": {}}
    logs = _labelled(args.pytest_log)
    ids = {step: pytest_failures(_read_log(path)) for step, path in logs.items()}
    for pkg, path in _labelled(args.vitest_json).items():
        ids[f"vitest-{pkg}"] = vitest_failures(_read_json(path), pkg)
    broken, notes = step_problems(selection, _labelled(args.rc), logs, ids)
    broken += [f"setup {n}: {o}" for n, o in _labelled(args.setup_outcome).items() if o in FAILED_SETUP]
    failed = sorted({i for found in ids.values() for i in found})
    result = build_result(args.pr, args.head_sha, selection, failed, broken, args.merge_state, notes)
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
