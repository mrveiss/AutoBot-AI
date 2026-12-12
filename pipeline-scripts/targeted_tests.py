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
from typing import Callable, Dict, Iterable, List, Optional, Sequence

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
#: pytest exit 5 is "no tests collected" (the marker expression can deselect every selected test); not a failure.
PYTEST_NO_TESTS = 5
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


def select(changed: Sequence[str], exists: Callable[[str], bool], root: str = "") -> Dict[str, object]:
    """The selection for a list of changed paths. ``exists`` answers whether a repo-relative path is a file."""
    python = [p for p in python_candidates(changed) if exists(p)]
    return {"python": python, "frontend": frontend_targets(changed, root)}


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


#: The merge ref states the workflow reports: tested (``ok``), no merge ref or ``mergeable == false`` (``conflict``),
#: or a merge ref whose second parent is not the pinned head (``stale``: refused, never tested).
MERGE_STATES = ("ok", "conflict", "stale")
#: The verdicts that leave the job green; ``fail`` and ``conflict`` fail it.
GREEN_VERDICTS = ("pass", "nothing-to-check")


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
) -> dict:
    """The ``pr-precheck-result`` document stack-land reads (dev-skills #178).

    A step that exited non-zero with no failing node id (a crash, a timeout, a failed merge) is named in ``failed`` as
    ``<step>: exit <rc>``, so a red run never reads as an empty failure list. A merge ref that is not ``ok`` is named
    ``merge: conflict`` / ``merge: stale``; ``conflict`` is its own verdict (the PR does not merge onto main).
    """
    if merge_state != "ok":
        broken = [f"merge: {merge_state}"] + broken
    return {
        "pr": pr,
        "head_sha": head_sha,
        "selected": selection,
        "failed": failed + broken,
        "verdict": verdict_of(selection, failed, broken, merge_state),
    }


def changed_files(base: str, head: str) -> List[str]:
    """Paths the pull request changes, three-dot from the merge base; deleted ones are excluded."""
    cmd = ["git", "diff", "--name-only", "--diff-filter=d", f"{base}...{head}"]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8").stdout
    return [line for line in out.splitlines() if line]


def _read_log(path: Optional[str]) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace") if path and Path(path).is_file() else ""


def _read_json(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).is_file() else {}


def cmd_select(args: argparse.Namespace) -> int:
    changed = changed_files(args.base, args.head)
    selection = select(changed, lambda p: Path(p).is_file(), str(Path.cwd()))
    python: List[str] = selection["python"]  # type: ignore[assignment]
    Path(args.out).write_text(json.dumps(selection, indent=2) + "\n", encoding="utf-8")
    for kind, files in split_python(python).items():
        Path(f"{args.out}.{kind}.txt").write_text("".join(f"{f}\n" for f in files), encoding="utf-8")
    sys.stdout.write(f"{len(changed)} changed file(s); selected {len(python)} python test file(s)\n")
    sys.stdout.write(f"frontend packages: {sorted(selection['frontend'])}\n")  # type: ignore[call-overload]
    if is_empty(selection):
        sys.stdout.write("NOTHING TO CHECK: this pull request changes no file that selects a test (verdict green).\n")
    return 0


def step_broken(step: str, code: str, ids: Dict[str, List[str]]) -> bool:
    """A non-zero step is broken unless it is explained by its own failing node ids (or is pytest's "no tests")."""
    kind = step.split("-")[0]
    if code == "0" or (kind == "pytest" and code == str(PYTEST_NO_TESTS)):
        return False
    return not ids.get(kind)


def cmd_verdict(args: argparse.Namespace) -> int:
    selection = _read_json(args.selection) or {"python": [], "frontend": {}}
    ids: Dict[str, List[str]] = {"pytest": [], "vitest": []}
    for log in args.pytest_log or []:
        ids["pytest"] += pytest_failures(_read_log(log))
    for item in args.vitest_json or []:
        package, _, path = item.partition("=")
        ids["vitest"] += vitest_failures(_read_json(path), package)
    broken = []
    for item in args.rc or []:
        step, _, code = item.partition("=")
        if step_broken(step, code, ids):
            broken.append(f"{step}: exit {code}")
    failed = sorted(set(ids["pytest"] + ids["vitest"]))
    result = build_result(args.pr, args.head_sha, selection, failed, broken, args.merge_state)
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
    ver.add_argument("--pytest-log", action="append")
    ver.add_argument("--vitest-json", action="append", help="<package>=<report path>")
    ver.add_argument("--merge-state", choices=MERGE_STATES, default="ok")
    ver.add_argument("--rc", action="append", help="<step>=<exit code>; steps named pytest-* or vitest-*")
    ver.set_defaults(func=cmd_verdict)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
