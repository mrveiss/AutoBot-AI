#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the python-suite shards must prove beyond "pytest exited 0" (#21359, #22910).

Restored from the pre-board guard lane that #22910 folded into the stack run. The invariants are the lane's,
now enforced by the suite itself:

* the EXECUTED test count under the guard roots is at least :data:`FLOOR_RATIO` of the tests ``.test_durations``
  records for those roots (1 on a cold cache). A skipped test is collected but is evidence of nothing, so a
  mass skip can neither satisfy the floor nor stay unnoticed;
* every recorded test file that still exists produced an executed test, or is an allowlisted skip;
* a skip under the guard roots that is not on ``suite_skip_allowlist.SKIP_ALLOWLIST`` (an unlisted file, or a
  listed file skipping for a new reason) turns the run red.

Skips outside the guard roots are reported, not judged (#15917): the summary counts them and names those whose
reason says a module could not be imported, so a test that did not run is not read as one that passed.

Why the floor is computed over the UNION of the shards, in the ``python-suite`` aggregate job: each shard runs
only its own slice of the roots (stable sharding balanced over the durations), so a per-shard floor of 90% of
all recorded tests would fail every shard, and a per-shard share would need the sharder's assignment. The
union is the whole selection, so the floor and the file check mean exactly what they meant in the lane.

Two commands, stdlib only:

* ``meta``  -- run in each shard, next to its ``junit.xml``: writes ``shard-meta.json`` (shard, splits, the
  floor and the required files, derived from the tree the shard tested);
* ``check`` -- run once in the aggregate job over the downloaded shard directories: prints the verdict and
  exits non-zero unless it is ``success`` or ``success_with_skips``.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import xml.etree.ElementTree as ET  # nosec B405  # parses the junit file pytest itself wrote
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import suite_junit as junit  # noqa: E402
from suite_skip_allowlist import SKIP_ALLOWLIST, AllowedSkip  # noqa: E402

#: The guard and tooling trees, as named in pytest.ini's ``testpaths`` and in the python-shard invocation.
GUARD_ROOTS = (
    "repo_tests",
    "pipeline-scripts",
    "tools",
    "autobot_shared",
    "scripts",
    "autobot-infrastructure/shared/scripts/hooks",
    "autobot-infrastructure/shared/scripts/monitoring",
    ".claude/skills/claims-audit",
    "autobot-infrastructure/shared/tests",
)

#: The suite's own record of the tests it runs, one node id per entry (restored from the Actions cache, #22743).
DURATIONS_FILE = ".test_durations"

#: Share of the recorded tests the run must still EXECUTE. The record is regenerated periodically, so the tree
#: can drift from it; the ratio only separates "drifted" from "ran the wrong thing or nothing".
FLOOR_RATIO = 0.9

#: A skip on the allowlist's neither class. Never accepted.
UNREVIEWED = "unreviewed"

SHARD_META = "shard-meta.json"
SHARD_JUNIT = "junit.xml"


def under_roots(path: str, roots: tuple[str, ...] = GUARD_ROOTS) -> bool:
    """Whether the file *path* (a node id's file part) sits under one of the guard *roots*."""
    return path.startswith(tuple(f"{r}/" for r in roots))


def _record(root: Path) -> dict[str, float]:
    """The durations record; empty when the Actions cache had no entry (a cold cache, #22743)."""
    try:
        return json.loads((root / DURATIONS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


#: Always collected on a stack run that selected a subset (#23551), whatever was selected.
ALWAYS_RUN_ROOTS = ("repo_tests",)


def in_selection(path: str, selection: frozenset[str]) -> bool:
    """Whether the run collected *path*: always-run roots, or a selected file or a file under a selected directory."""
    if under_roots(path, ALWAYS_RUN_ROOTS):
        return True
    return any(path == sel or path.startswith(sel.rstrip("/") + "/") for sel in selection)


def read_selection(path: str) -> frozenset[str] | None:
    """The selected test paths in the selection file *path*; ``None`` (the whole suite ran) when no file is given."""
    if not path:
        return None
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip() for line in lines if line.strip())


def guard_durations(root: Path, selection: frozenset[str] | None = None) -> dict[str, float]:
    """The part of ``.test_durations`` under the guard roots that the run collected (all when no *selection*)."""
    return {
        node: seconds
        for node, seconds in _record(root).items()
        if under_roots(node) and (selection is None or in_selection(node.split("::", 1)[0], selection))
    }


def required_files(root: Path, selection: frozenset[str] | None = None) -> list[str]:
    """Recorded test files the run collected that exist in the tested tree: each must produce a test."""
    files = {node.split("::", 1)[0] for node in guard_durations(root, selection)}
    return sorted(f for f in files if (root / f).is_file())


def floor_for(root: Path, ratio: float = FLOOR_RATIO, selection: frozenset[str] | None = None) -> int:
    """The executed-test floor: a share of the collected recorded tests, and 1 (something must run) on a cold cache."""
    return max(1, math.floor(len(guard_durations(root, selection)) * ratio))


def build_meta(root: Path, shard: int, splits: int, selection: frozenset[str] | None = None) -> dict[str, Any]:
    """What one shard records about the tree it tested; *selection* is what a stack run chose to collect (#23588)."""
    return {
        "shard": shard,
        "splits": splits,
        "floor": floor_for(root, selection=selection),
        "required_files": required_files(root, selection),
    }


def skip_class(nodeid: str, reason: str, allowlist: tuple[AllowedSkip, ...] = SKIP_ALLOWLIST) -> str:
    """The class of a skip of *nodeid* for *reason*: file AND reason prefix must match, else ``unreviewed``."""
    file = junit.file_of(nodeid)
    for entry in allowlist:
        dotted = entry.file[:-3].replace("/", ".")
        if file in (entry.file, dotted) and reason.startswith(entry.reason_prefix):
            return entry.skip_class
    return UNREVIEWED


def is_allowed_skip(nodeid: str, reason: str, allowlist: tuple[AllowedSkip, ...] = SKIP_ALLOWLIST) -> bool:
    """Whether a skip of *nodeid* for *reason* is a reviewed one."""
    return skip_class(nodeid, reason, allowlist) != UNREVIEWED


def missing_module_skip(reason: str) -> bool:
    """Whether pytest's or the test's skip *reason* says an import failed; a reworded reason is not seen."""
    return reason.startswith("could not import") or "No module named" in reason


def _classified(raw: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Each raw skip under the guard roots with its class and whether it is on the allowlist."""
    rows = []
    for skip in raw:
        if under_roots(junit.file_of(skip["nodeid"])):
            klass = skip_class(skip["nodeid"], skip["reason"])
            rows.append({**skip, "allowed": klass != UNREVIEWED, "skip_class": klass})
    return rows


def _absorb(meta: dict[str, Any], junit_file: Path, total: dict[str, Any]) -> list[str]:
    """Add one shard's junit to *total*; the problem when it is missing or cannot be read."""
    shard = meta.get("shard")
    if not junit_file.is_file():
        return [f"shard {shard}: {SHARD_JUNIT} is missing"]
    try:
        parsed = junit.parse_junit(junit_file)
    except (ET.ParseError, OSError) as err:
        return [f"shard {shard}: {SHARD_JUNIT} is unreadable ({err})"]
    skipped = _classified(parsed["skipped"])
    ran = {f for f in parsed["ran"] if under_roots(f)}
    total["executed"] += sum(1 for f in parsed["ran_each"] if under_roots(f))
    total["failed"] += parsed["failed"]
    total["skipped"] += skipped
    total["outside"] += [s for s in parsed["skipped"] if not under_roots(junit.file_of(s["nodeid"]))]
    total["produced"] |= ran | {junit.file_of(s["nodeid"]) for s in skipped if s["allowed"]}
    return []


def read_shards(directory: Path) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    """Every shard's meta, the sum of its junit file, and what could not be read."""
    metas, problems = [], []
    total: dict[str, Any] = {"executed": 0, "failed": [], "skipped": [], "outside": [], "produced": set()}
    for meta_path in sorted(directory.rglob(SHARD_META)):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except ValueError as err:
            problems.append(f"{meta_path.parent.name}: {SHARD_META} is unreadable ({err})")
            continue
        metas.append(meta)
        problems += _absorb(meta, meta_path.parent / SHARD_JUNIT, total)
    return metas, total, problems


def shard_problems(metas: list[dict[str, Any]], expected_splits: int) -> list[str]:
    """Reasons the shards do not add up to a complete run: a missing, surplus or duplicated shard, or differing splits.

    *expected_splits* of 0 takes the split count the shards themselves report (the matrix length, one source).
    """
    if not metas:
        return ["no shard reported"]
    numbers = [int(m["shard"]) for m in metas]
    duplicated = sorted({n for n in numbers if numbers.count(n) > 1})
    if duplicated:
        return [f"shard {n} reported more than once" for n in duplicated]
    splits = {int(m["splits"]) for m in metas}
    reported = set(numbers)
    expected_splits = expected_splits or max(splits)
    if splits != {expected_splits} or reported != set(range(1, expected_splits + 1)):
        return [f"shards reported {sorted(reported)} of splits {sorted(splits)}, expected 1..{expected_splits}"]
    return []


def file_problems(required: list[str], produced: set[str]) -> list[str]:
    """Recorded test files that produced no executed or allowlisted-skipped test."""
    return [
        f"recorded test file produced no test (deleted, deselected, or lost to collection): {path}"
        for path in required
        if path not in produced
    ]


def guards_status(problems: list[str], counts: dict[str, int], floor: int) -> str:
    """``success`` only when the run was complete, no test failed and the floor EXECUTED.

    *counts* holds ``executed``, ``failed`` and ``allowed_skips``.
    """
    if problems or counts["failed"] or counts["executed"] < floor:
        return "failure"
    return "success_with_skips" if counts["allowed_skips"] else "success"


def skip_class_counts(skipped: list[dict[str, Any]]) -> dict[str, int]:
    """How many skips fall in each class, every class present (zero included)."""
    names = sorted({entry.skip_class for entry in SKIP_ALLOWLIST})
    return {name: sum(1 for s in skipped if s["skip_class"] == name) for name in (*names, UNREVIEWED)}


def _floor_problem(executed: int, floor: int) -> list[str]:
    return (
        [f"executed {executed} test(s) under the guard roots, below the floor of {floor}"] if executed < floor else []
    )


def evaluate_suite_evidence(directory: Path, expected_splits: int) -> dict[str, Any]:
    """The verdict over every shard directory under *directory*."""
    metas, total, problems = read_shards(directory)
    required = sorted({f for m in metas for f in m.get("required_files") or []})
    floor = max([int(m.get("floor") or 0) for m in metas] or [1])
    problems += shard_problems(metas, expected_splits) + file_problems(required, total["produced"])
    unreviewed = [s for s in total["skipped"] if not s["allowed"]]
    problems += [f"skip not on the reviewed allowlist: {s['nodeid']}: {s['reason']}" for s in unreviewed]
    problems += _floor_problem(total["executed"], floor)
    problems += [f"failed: {t['nodeid']} ({t['kind']}): {t['message']}" for t in total["failed"]]
    allowed = len(total["skipped"]) - len(unreviewed)
    counts = {"executed": total["executed"], "failed": len(total["failed"]), "allowed_skips": allowed}
    return {
        "status": guards_status(problems, counts, floor),
        "executed": total["executed"],
        "floor": floor,
        "skipped": len(total["skipped"]),
        "unreviewed_skips": len(unreviewed),
        "skip_classes": skip_class_counts(total["skipped"]),
        "shards": len(metas),
        "skipped_tests": total["skipped"],
        "skipped_outside_roots": len(total["outside"]),
        "missing_module_skips": [s for s in total["outside"] if missing_module_skip(s["reason"])],
        "problems": problems,
    }


def render_suite_evidence_summary(result: dict[str, Any]) -> str:
    """The job summary: status, counts, every problem and every skipped test with its standing."""
    classes = ", ".join(f"{name} {count}" for name, count in result["skip_classes"].items())
    lines = [
        f"## python-suite evidence: {result['status']}",
        f"{result['executed']} executed under the guard roots (floor {result['floor']}), "
        f"{result['skipped']} skipped, {result['shards']} shard(s). Skips by class: {classes}.",
        "",
    ]
    lines += [f"- problem: {p}" for p in result["problems"]]
    for skip in result["skipped_tests"]:
        standing = "NOT ON THE ALLOWLIST" if not skip["allowed"] else f"allowlisted, {skip['skip_class']}"
        lines.append(f"- {standing}: `{skip['nodeid']}`: {skip['reason'] or '(no reason)'}")
    return "\n".join(lines + _outside_lines(result)) + "\n"


#: The summary names at most this many; the count is always the whole number.
MAX_MISSING_MODULE_LINES = 100


def _outside_lines(result: dict[str, Any]) -> list[str]:
    """The skips outside the guard roots: how many did not run, and which of them lacked a module."""
    missing = result["missing_module_skips"]
    head = (
        f"Outside the guard roots {result['skipped_outside_roots']} test(s) were skipped (did not run, not judged), "
        f"{len(missing)} of them on a module that could not be imported."
    )
    named = [f"- not run: `{s['nodeid']}`: {s['reason']}" for s in missing[:MAX_MISSING_MODULE_LINES]]
    return ["", head, *named]


def _escape_command(text: str) -> str:
    """Workflow-command data: ``%``, CR and LF must be escaped or the line ends early."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


#: GitHub shows at most ten annotations of one level per step; the full list is in the summary.
MAX_ERROR_LINES = 9


def workflow_commands(result: dict[str, Any]) -> list[str]:
    """One ``::error::`` per problem (capped); a clean verdict prints a single notice."""
    if result["status"] in ("success", "success_with_skips"):
        return [f"::notice::python-suite evidence {result['status']}: executed={result['executed']}"]
    return [f"::error::{_escape_command(p)}" for p in result["problems"][:MAX_ERROR_LINES]]


def _check(args: argparse.Namespace) -> int:
    result = evaluate_suite_evidence(Path(args.shards), args.splits)
    markdown = render_suite_evidence_summary(result)
    sys.stdout.write(markdown + "\n".join(workflow_commands(result)) + "\n")
    if args.markdown:
        Path(args.markdown).write_text(markdown, encoding="utf-8")
    return 0 if result["status"] in ("success", "success_with_skips") else 1


def _write_meta(args: argparse.Namespace) -> int:
    meta = build_meta(Path.cwd(), args.shard, args.splits, read_selection(args.selection))
    Path(args.out).write_text(json.dumps(meta) + "\n", encoding="utf-8")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    meta = sub.add_parser("meta")
    meta.add_argument("--shard", type=int, required=True)
    meta.add_argument("--splits", type=int, required=True)
    meta.add_argument("--out", required=True)
    meta.add_argument("--selection", default="", help="the stack run's selection file; empty = the whole suite ran")
    check = sub.add_parser("check")
    check.add_argument("--shards", required=True)
    check.add_argument("--splits", type=int, default=0)
    check.add_argument("--markdown", default="")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return _write_meta(args) if args.command == "meta" else _check(args)


if __name__ == "__main__":
    sys.exit(main())
