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

* Stack runs (#23551): ``stack`` prints the tests a landing stack's changes can reach (importers made transitive through
  source files, plus tests naming a changed file by path) or ``FULL``; the fallback rules and the periodic safety net
  live in ``targeted_scope.py``. The pre-check's ``select`` runs the same
  ``stack_selection`` (no ordinal: it has no safety net), keeping the ``repo_tests/`` guards it selects since nothing
  else runs them there; a FULL answer is ``too-broad``, never a pass.

Subcommands: ``select`` (changed files -> selection JSON) and ``verdict`` (selection + run outputs -> the
``pr-precheck-result`` JSON, verdict ``pass`` | ``fail`` | ``conflict`` | ``nothing-to-check`` | ``too-broad``).
An empty selection is ``nothing-to-check`` and one over a pytest session's cap (``PR_PRECHECK_MAX_TESTS``,
``PR_PRECHECK_MAX_SLM_TESTS``) is ``too-broad`` (that part runs only the direct rule's files, if within the cap):
both said loudly, neither a pass.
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
from targeted_imports import (  # noqa: E402  # the importers rule (#23083), split out for the file-size ceiling
    SLM_BACKEND_DIR,
    imported_names,
    importer_tests,
    is_test_file,
    module_names,
    pythonpath_roots,
    reached_sources,
)
from targeted_scope import (  # noqa: E402  # the stack-run rules (#23551), split out for the file-size ceiling
    FULL_SENTINEL,
    conftest_reach,
    conftest_tests,
    full_suite_reason,
    path_ref_tests,
    shared_changes,
    shared_reason,
    unexplained_empty,
)

from autobot_shared.paths import scrubbed_git_env  # noqa: E402  # GIT_DIR in a hook must not redirect git (#15783)

__all__ = ["SLM_BACKEND_DIR", "importer_tests", "imported_names", "is_test_file", "module_names", "pythonpath_roots"]

#: The two frontend packages, by directory.
FRONTEND_PACKAGES = ("autobot-frontend", "autobot-slm-frontend")
#: The shared UI kit both packages resolve ``@autobot/ui`` to.
KIT_DIR = "libs/autobot-ui"
FRONTEND_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue")
#: Vitest's default ``forceRerunTriggers`` include ``**/{vitest,vite}.config.*`` (both locked versions): ``related`` on
#: such a file runs EVERY spec. It is therefore never a target; a config-only change selects nothing (said loudly).
FORCE_RERUN_CONFIG = re.compile(r"^(vitest|vite)\.config\.")
#: Same rows as stack-land's GUARD_TESTS: (changed-path pattern, guard test it selects).
GUARD_TESTS = (
    ("pipeline-scripts/preboard_guard_lane_skips.py", "repo_tests/preboard_guard_lane_21359_test.py"),
    ("*_test.py", "repo_tests/preboard_guard_lane_21359_test.py"),
)
#: The most test files each pytest session may name (env-backed, #23083): the backend session and the SLM session have
#: budgets of their own. Over its cap that part runs only the direct rule's files and the verdict is
#: ``too-broad`` (a hub module, such as a config or auth helper, selects hundreds of tests, which no pre-check bounded
#: to minutes can run). The frontend selection is independent and still runs. Read at ``select`` time by ``env_cap``,
#: so a malformed value is a loud ``select`` failure naming the variable, not a traceback at import.
ENV_MAX_TESTS, DEFAULT_MAX_TESTS = "PR_PRECHECK_MAX_TESTS", 150
ENV_MAX_SLM_TESTS, DEFAULT_MAX_SLM_TESTS = "PR_PRECHECK_MAX_SLM_TESTS", 40
#: Guards that run on every stack, whatever the selection; a stack selection never lists them.
ALWAYS_RUN_DIR = "repo_tests/"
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


def is_frontend_target(path: str) -> bool:
    """A changed frontend code file ``vitest related`` can map to specs: not a config that forces the full suite."""
    return path.endswith(FRONTEND_EXTENSIONS) and not FORCE_RERUN_CONFIG.match(path.rsplit("/", 1)[-1])


def is_frontend_code(path: str) -> bool:
    """A frontend code file inside a frontend package or the shared kit; ``scripts/x.js`` is not one."""
    return is_frontend_target(path) and path.startswith(tuple(f"{d}/" for d in (*FRONTEND_PACKAGES, KIT_DIR)))


def frontend_targets(changed: Sequence[str], root: str) -> Dict[str, List[str]]:
    """``{package: [file, ...]}`` for ``vitest related``: the package's own files relative to it, then kit files."""
    kit = [f"{root}/{p}" for p in changed if p.startswith(KIT_DIR + "/") and is_frontend_target(p)]
    out: Dict[str, List[str]] = {}
    for package in FRONTEND_PACKAGES:
        prefix = package + "/"
        own = [p[len(prefix) :] for p in changed if p.startswith(prefix) and is_frontend_target(p)]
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
    selected: Optional[Sequence[str]] = None,
) -> Dict[str, object]:
    """The selection for a list of changed paths. ``exists`` answers whether a repo-relative path is a file.

    ``selected`` (the pre-check's path, from ``stack_selection``) replaces the direct python rule below; only the
    split, the caps and the frontend targets are then applied here.

    ``tests`` maps every test file's path to its text (enables the importers rule); ``roots`` are pytest's pythonpath.
    A pytest part (backend, SLM) over its cap is dropped and recorded in ``too_broad`` with its count and cap; the list
    is never cut and the frontend selection is unaffected.
    """
    found = (
        list(selected)
        if selected is not None
        else python_candidates(changed) + (importer_tests(changed, tests, roots) if tests else [])
    )
    parts = split_python([p for p in dict.fromkeys(found) if exists(p)])
    over = {k: {"count": len(parts[k]), "cap": c} for k, c in (("backend", cap), ("slm", slm_cap)) if len(parts[k]) > c}
    python = [p for kind in ("backend", "slm") if kind not in over for p in parts[kind]]
    selection: Dict[str, object] = {"python": python, "frontend": frontend_targets(changed, root)}
    if over:
        selection["too_broad"] = over
    return selection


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


def _vitest_shape_ok(report: dict) -> bool:
    """``testResults`` is a list of objects whose ``assertionResults`` (when present) are lists of objects."""
    files = report.get("testResults", [])
    if not isinstance(files, list) or not all(isinstance(f, dict) for f in files):
        return False
    nested = [f.get("assertionResults", []) for f in files]
    return all(isinstance(n, list) and all(isinstance(a, dict) for a in n) for n in nested)


def read_vitest(path: str, package: str) -> Tuple[List[str], str]:
    """``(failing ids, state)`` of one package's JSON report.

    ``state`` is ``ran`` (a test passed or failed), ``empty`` (a valid report in which no test ran), ``missing`` (no
    report file) or ``unreadable`` (not JSON: a run killed mid-write leaves a truncated file). The caller turns each
    into a finding, so a bad report never hides the exit code or the other packages' results.
    """
    file = Path(path)
    if not file.is_file():
        return [], "missing"
    try:
        report = json.loads(file.read_text(encoding="utf-8"))
    except ValueError:
        return [], "unreadable"
    if not isinstance(report, dict):
        return [], "unreadable"
    if not _vitest_shape_ok(report):
        return [], "unreadable"
    ids = vitest_failures(report, package)
    results = [a for f in report.get("testResults", []) for a in f.get("assertionResults", [])]
    return ids, "ran" if ids or any(a.get("status") in ("passed", "failed") for a in results) else "empty"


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


def _git_paths(*cmd: str) -> List[str]:
    """The paths a git command prints with ``-z``: NUL-delimited, so a name git would otherwise quote (a space, a
    non-ASCII byte, a newline) arrives byte for byte. Read as bytes: text mode would turn a ``\\r`` into a newline."""
    run = subprocess.run(["git", *cmd], check=True, capture_output=True, env=scrubbed_git_env())
    return [name for name in run.stdout.decode("utf-8", errors="surrogateescape").split("\0") if name]


def changed_files(base: str, head: str, include_deleted: bool = False, dots: str = "...") -> List[str]:
    """Paths the pull request changes, three-dot from the merge base; deleted ones are excluded unless asked for
    (a stack run needs them: a removed module still breaks its importers). ``dots=".."`` for a base fetched alone
    (no history to find a merge base in); a stack is cut from its base commit, so the two forms agree there."""
    flags = [] if include_deleted else ["--diff-filter=d"]
    # --no-renames: a rename is a delete plus an add, so the old module's importers are reached (#23551)
    return _git_paths("diff", "-z", "--name-only", "--no-renames", *flags, f"{base}{dots}{head}")


def load_tests() -> Dict[str, str]:
    """``{path: text}`` of every tracked test file in the checkout."""
    names = _git_paths("ls-files", "-z", "*.py")
    return {n: Path(n).read_text(encoding="utf-8", errors="replace") for n in names if is_test_file(n)}


def load_sources() -> Dict[str, str]:
    """``{path: text}`` of every tracked non-test ``.py`` in the checkout (the import graph's nodes)."""
    names = _git_paths("ls-files", "-z", "*.py")
    return {n: Path(n).read_text(encoding="utf-8", errors="replace") for n in names if not is_test_file(n)}


def _read_log(path: Optional[str]) -> str:
    return Path(path).read_text(encoding="utf-8", errors="replace") if path and Path(path).is_file() else ""


def _read_json(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8")) if Path(path).is_file() else {}


def _labelled(items: Optional[Iterable[str]]) -> Dict[str, str]:
    """``["a=b", ...]`` -> ``{"a": "b"}`` (split on the first ``=``)."""
    return {k: v for k, _, v in (item.partition("=") for item in items or [])}


def _precheck_selection(changed: Sequence[str], present: Sequence[str], cap: int, slm_cap: int) -> Dict[str, object]:
    """The pre-check's selection: python through ``stack_selection``, frontend from the files still present.

    A part over its cap runs the direct rule's files instead (none when those are over it too); it stays too-broad.
    """
    ini = Path("pytest.ini")
    roots = pythonpath_roots(ini.read_text(encoding="utf-8")) if ini.is_file() else ["."]
    roots += [SLM_BACKEND_DIR] * (SLM_BACKEND_DIR not in roots)  # the SLM session's root; not on pytest.ini's path
    tests = load_tests()
    paths, reason = stack_selection(changed, tests, load_sources(), roots, keep_guards=True)
    exists = lambda p: Path(p).is_file()  # noqa: E731
    selection = select_tests(present, exists, str(Path.cwd()), tests, roots, cap, slm_cap, paths or [])
    narrow = select_tests(changed, exists, "", tests, roots, cap, slm_cap)
    direct = split_python(narrow["python"])  # type: ignore[arg-type]
    for kind, part in selection.get("too_broad", {}).items():  # type: ignore[attr-defined]
        selection["python"] += direct[kind]  # type: ignore[operator]  # over cap: the direct rule, so some python runs
        part["direct"] = len(direct[kind])
    if paths is None:  # FULL: the pre-check cannot run the suite, so it is too broad, not a pass
        over: Dict[str, object] = dict(selection.get("too_broad", {}))  # type: ignore[call-overload]
        selection["too_broad"] = {FULL_SENTINEL.lower(): {"reason": reason}, **over}
    return selection


def cmd_select(args: argparse.Namespace) -> int:
    try:
        cap, slm_cap = env_cap(ENV_MAX_TESTS, DEFAULT_MAX_TESTS), env_cap(ENV_MAX_SLM_TESTS, DEFAULT_MAX_SLM_TESTS)
    except ValueError as error:
        sys.stdout.write(f"::error title=select::{error}\n")
        return 1
    # Deletions reach the selector (a removed module breaks its importers); vitest gets only files that still exist.
    changed = changed_files(args.base, args.head, include_deleted=True)
    selection = _precheck_selection(changed, changed_files(args.base, args.head), cap, slm_cap)
    python: List[str] = selection["python"]  # type: ignore[assignment]
    Path(args.out).write_text(json.dumps(selection, indent=2) + "\n", encoding="utf-8")
    for kind, files in split_python(python).items():
        listing = "".join(f"{f}\0" for f in files).encode("utf-8", errors="surrogateescape")
        Path(f"{args.out}.{kind}.txt").write_bytes(listing)
    sys.stdout.write(f"{len(changed)} changed file(s); selected {len(python)} python test file(s)\n")
    sys.stdout.write(f"frontend packages: {sorted(selection['frontend'])}\n")  # type: ignore[call-overload]
    if selection.get("too_broad"):
        sys.stdout.write(f"TOO BROAD: {selection['too_broad']}; only direct-rule files run there. NOT a pass.\n")
    elif is_empty(selection):
        sys.stdout.write("NOTHING TO CHECK: no changed file selects a test. This is NOT a pass: the PR is unchecked.\n")
    return 0


def stack_selection(
    changed: Sequence[str],
    tests: Mapping[str, str],
    sources: Mapping[str, str],
    roots: Sequence[str],
    ordinal: Optional[int] = None,
    keep_guards: bool = False,
) -> Tuple[Optional[List[str]], str]:
    """``(test paths, "")`` for a stack's changes, or ``(None, reason)`` when the whole suite must run (#23551).

    ``repo_tests/`` guards run on every stack, so they are never listed. An empty list is a real answer for a diff
    without python (docs, frontend); a python diff that selects nothing is not, and falls back. ``keep_guards`` (the
    pre-check, which runs nothing else) keeps the ``repo_tests/`` files the selection reaches.
    """
    reason = full_suite_reason(changed, ordinal)
    if reason:
        return None, reason
    shared = bool(shared_changes(changed, is_test_file))
    extra, reason = conftest_reach(reached_sources(changed, sources, roots), tests, shared)
    if reason:
        return None, reason
    found = python_candidates(changed) + importer_tests(changed, tests, roots, sources)
    found += path_ref_tests(changed, tests, is_test_file) + conftest_tests(changed, tests) + extra
    selected = [p for p in dict.fromkeys(found) if p in tests]
    if unexplained_empty(changed, selected, is_frontend_code):
        return None, "selector returned nothing for a diff that is not only documentation or frontend code"
    reason = shared_reason(selected) if shared or not keep_guards else ""  # stack over the cap: full (#23643)
    keep = [p for p in selected if keep_guards or not p.startswith(ALWAYS_RUN_DIR)]
    return (None, reason) if reason else (sorted(keep), "")


def _read_listing(path: str) -> List[str]:
    """Changed paths from a file, one per line or NUL-delimited: a name may hold a space."""
    return [p for p in re.split(r"[\n\0]", Path(path).read_text(encoding="utf-8")) if p]


def cmd_stack(args: argparse.Namespace) -> int:
    """Print the selected test paths one per line, or ``FULL`` (reason on stderr). Any failure is FULL, said loudly."""
    try:
        changed = _read_listing(args.files_from) if args.files_from else []
        changed = changed or changed_files(args.base, args.head, include_deleted=True, dots="..")
        ini = Path("pytest.ini")
        roots = (pythonpath_roots(ini.read_text(encoding="utf-8")) if ini.is_file() else ["."]) + [SLM_BACKEND_DIR]
        paths, reason = stack_selection(changed, load_tests(), load_sources(), roots, args.ordinal)
    except Exception as error:  # noqa: BLE001  # an unusable selector must never skip tests: it is the FULL case
        paths, reason = None, f"selector failed: {type(error).__name__}: {error}"
    if paths is None:
        sys.stderr.write(f"{FULL_SENTINEL}: {reason}\n")
        sys.stdout.write(f"{FULL_SENTINEL}\n")
        return 0
    sys.stdout.write("".join(f"{p}\n" for p in paths))
    sys.stderr.write(f"selected {len(paths)} test file(s) for {len(changed)} changed path(s)\n")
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


def vitest_finding(step: str, code: str, state: str) -> Tuple[Optional[str], Optional[str]]:
    """``(broken, note)`` from a vitest report's state: a truncated report is red, an exit 0 with no test is a no-op.

    ``--passWithNoTests`` makes "no spec imports the changed file" exit 0, which must never read as a pass."""
    if state == "unreadable":
        return f"{step}: report unreadable (truncated or not JSON)", None
    if code == "0" and state == "empty":
        return None, f"{step}: vitest ran no test"
    if code == "0" and state == "missing":
        return None, f"{step}: vitest wrote no report, so no test is proven to have run"
    return None, None


def step_problems(
    selection: Dict[str, object],
    rcs: Dict[str, str],
    logs: Dict[str, str],
    ids: Dict[str, List[str]],
    vitest_states: Optional[Mapping[str, str]] = None,
) -> Tuple[List[str], List[str], Set[str]]:
    """``(broken, notes, no_op)``: a required step with no exit code did not run (a vacuous green otherwise).

    ``no_op`` holds the steps that ran nothing (pytest deselected or collected nothing; vitest ran no test)."""
    broken = [f"{step}: did not run" for step in required_steps(selection) if step not in rcs]
    notes: List[str] = []
    no_op: Set[str] = set()
    for step, code in rcs.items():
        bad, note = classify_step(step, code, _read_log(logs.get(step)), ids.get(step, []))
        more_bad, more_note = vitest_finding(step, code, (vitest_states or {}).get(step, ""))
        broken += [b for b in (bad, more_bad) if b]
        note = note or more_note
        notes += [note] if note else []
        if note:
            no_op.add(step)
    return broken, notes, no_op


def _vitest_reports(pairs: Optional[Iterable[str]]) -> Tuple[Dict[str, List[str]], Dict[str, str]]:
    """``--vitest-json <package>=<path>`` -> (failing ids, report state), keyed by the ``vitest-<package>`` step."""
    ids: Dict[str, List[str]] = {}
    states: Dict[str, str] = {}
    for package, path in _labelled(pairs).items():
        ids[f"vitest-{package}"], states[f"vitest-{package}"] = read_vitest(path, package)
    return ids, states


def cmd_verdict(args: argparse.Namespace) -> int:
    selection = _read_json(args.selection)
    missing = [] if selection or args.merge_state != "ok" else ["select: did not produce a selection"]
    selection = selection or {"python": [], "frontend": {}}
    logs = _labelled(args.pytest_log)
    ids = {step: pytest_failures(_read_log(path)) for step, path in logs.items()}
    vitest_ids, vitest_states = _vitest_reports(args.vitest_json)
    ids.update(vitest_ids)
    rcs = _labelled(args.rc)
    broken, notes, no_op = step_problems(selection, rcs, logs, ids, vitest_states)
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
    sel = sub.add_parser("select", help="changed files -> selection JSON (+ .backend.txt / .slm.txt, NUL-delimited)")
    sel.add_argument("--base", required=True)
    sel.add_argument("--head", required=True)
    sel.add_argument("--out", required=True)
    sel.set_defaults(func=cmd_select)
    stk = sub.add_parser("stack", help="stack run: changed files -> test paths one per line, or FULL (#23551)")
    stk.add_argument("--base", default="")
    stk.add_argument("--head", default="")
    stk.add_argument("--files-from", help="a file of changed paths (whitespace-separated) instead of base/head")
    stk.add_argument("--ordinal", type=int, help="this stack's number; a multiple of TEST_SELECTION_FULL_EVERY is FULL")
    stk.set_defaults(func=cmd_stack)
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
