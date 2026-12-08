#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Report which ``repo_tests`` modules a subject-scoped run would skip (#22586, phase 1 of #22584).

It prints a job summary and writes a JSON artifact. Its one gating output is ``frontend_only`` (#22584 phase 2):
when true, ci.yml runs only the frontend-subject guards instead of the full Python suite.
A non-pull-request run (no base), a ``ci:full`` label and any unclaimed changed path all report
"everything runs", which is what the full suite does today.
"""

from __future__ import annotations

import argparse
import json
import subprocess  # nosec B404  # git, argv list, no shell
import sys
from pathlib import Path

import guard_subjects as gs

from autobot_shared.logging_manager import get_logger, setup_logging
from autobot_shared.paths import scrubbed_git_env

logger = get_logger(__name__)

DURATIONS_FILE = ".test_durations"
FULL_LABEL = "ci:full"
SKIP_LIST_LIMIT = 50
FRONTEND_SUBJECT = "frontend"
FRONTEND_BASE = "main"


def pr_changed_paths_for_subjects(root: Path, base: str, head: str) -> list[str]:
    """Files the head changes against the merge base (three-dot); empty without a base."""
    if not base or not head:
        return []
    out = subprocess.run(  # nosec B603 B607  # git, argv list
        ["git", "-C", str(root), "diff", "--name-only", f"{base}...{head}"],
        capture_output=True,
        text=True,
        check=True,
        env=scrubbed_git_env(),
    ).stdout
    return [line for line in out.splitlines() if line]


def declarations(root: Path, modules: list[str]) -> tuple[dict[str, tuple[str, ...]], dict[str, list[str]]]:
    """``(accepted, rejected)``: accepted declarations by module, and the problems of each rejected one."""
    accepted: dict[str, tuple[str, ...]] = {}
    rejected: dict[str, list[str]] = {}
    for module in modules:
        source = (root / module).read_text(encoding="utf-8")
        try:
            declared = gs.parse_subjects(source)
            problems = gs.declaration_problems(root, source)
        except (gs.SubjectError, SyntaxError) as exc:
            declared, problems = None, [str(exc)]
        if problems:
            rejected[module] = problems
        elif declared is not None:
            accepted[module] = declared
    return accepted, rejected


def seconds_by_module(root: Path) -> dict[str, float] | None:
    """Recorded seconds per test file, from the durations file; None when it is absent or records nothing.

    The file is no longer committed (#22743): it comes from the Actions cache, which this report's job does not
    restore. Absent or empty means "not measured here", so it is None rather than an empty map that would total to 0.0.
    """
    path = root / DURATIONS_FILE
    if not path.is_file():
        return None
    totals: dict[str, float] = {}
    for node_id, seconds in json.loads(path.read_text(encoding="utf-8")).items():
        file = node_id.split("::", 1)[0]
        totals[file] = totals.get(file, 0.0) + float(seconds)
    return totals or None  # an empty record is no measurement either


def recorded_seconds(seconds: dict[str, float] | None, modules: list[str]) -> float | None:
    """Total recorded seconds of *modules*; None (unknown) when no durations file was read, never 0.0."""
    return None if seconds is None else round(sum(seconds.get(m, 0.0) for m in modules), 1)


def guard_subject_plan(root: Path, base: str, head: str, labels: str) -> dict:
    """The plan for one run: what is selected, and which declared modules a scoped run would leave out."""
    changed = pr_changed_paths_for_subjects(root, base, head)
    selected, everything = gs.resolve_guard_subjects(changed)
    forced = FULL_LABEL in labels
    modules = [p.relative_to(root).as_posix() for p in gs.guard_modules(root)]
    accepted, rejected = declarations(root, modules)
    would_skip = (
        [] if (everything or forced) else sorted(m for m, s in accepted.items() if not gs.module_runs(s, selected))
    )
    seconds = seconds_by_module(root)
    return {
        "everything": everything or forced,
        "forced_by_label": forced,
        "changed_paths": len(changed),
        "selected_subjects": sorted(selected),
        "guard_modules": len(modules),
        "declared_modules": len(accepted),
        "rejected_declarations": rejected,
        "would_skip": would_skip,
        "would_skip_seconds": recorded_seconds(seconds, would_skip),
        "total_guard_seconds": recorded_seconds(seconds, modules),
    }


def is_frontend_only(plan: dict, base_ref: str) -> bool:
    """#22584 phase 2: True only for a pull request into main, not forced by `ci:full`, changing only frontend paths.

    Fail closed: a forced (``ci:full``) run, an unclaimed path, no paths, another base or subject is False.
    """
    return base_ref == FRONTEND_BASE and not plan["everything"] and plan["selected_subjects"] == [FRONTEND_SUBJECT]


def modules_for_subject(root: Path, subject: str) -> list[str]:
    """The ``repo_tests`` modules a run scoped to ``subject`` still runs: untagged (global) and tagged for it.

    A rejected declaration counts as untagged, so it runs (fail closed).
    """
    modules = sorted(p.relative_to(root).as_posix() for p in gs.guard_modules(root))
    accepted, _rejected = declarations(root, modules)
    selected = frozenset({subject})
    return [m for m in modules if gs.module_runs(accepted.get(m), selected)]


def write_frontend_only_output(path: str, value: bool) -> None:
    """Append ``frontend_only=true|false`` to a ``GITHUB_OUTPUT`` file."""
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"frontend_only={'true' if value else 'false'}\n")


def _seconds_cell(plan: dict) -> str:
    """``skip / total`` seconds, or a label saying they are unknown: a cold read must not print as 0.0 / 0.0."""
    if plan["total_guard_seconds"] is None:
        return f"unknown ({DURATIONS_FILE} not restored in this job)"
    return f"{plan['would_skip_seconds']} / {plan['total_guard_seconds']}"


def guard_plan_summary(plan: dict) -> str:
    """The job summary: one table of the plan and the modules a scoped run would skip."""
    scope = "everything runs" if plan["everything"] else "scoped to " + ", ".join(plan["selected_subjects"])
    lines = [
        "### Guard subjects",
        "",
        "| fact | value |",
        "|---|---|",
        f"| plan | {scope} |",
        f"| changed paths | {plan['changed_paths']} |",
        f"| repo_tests modules / declaring a subject | {plan['guard_modules']} / {plan['declared_modules']} |",
        f"| modules a scoped run would skip | {len(plan['would_skip'])} |",
        f"| their recorded seconds / all repo_tests | {_seconds_cell(plan)} |",
        f"| rejected declarations | {len(plan['rejected_declarations'])} |",
        "",
    ]
    lines += [f"- `{m}`" for m in plan["would_skip"][:SKIP_LIST_LIMIT]]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    setup_logging()  # script startup: file logging on (#20894)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".")
    parser.add_argument("--base", default="")
    parser.add_argument("--head", default="")
    parser.add_argument("--labels", default="")
    parser.add_argument("--base-ref", default="")
    parser.add_argument("--json-out", default="")
    parser.add_argument("--summary-out", default="")
    parser.add_argument("--github-output", default="", help="append frontend_only=true|false (#22584 phase 2)")
    parser.add_argument("--list-modules-for", default="", help="print the repo_tests modules a run for a subject runs")
    args = parser.parse_args(argv)
    if args.list_modules_for:
        sys.stdout.write("\n".join(modules_for_subject(Path(args.root).resolve(), args.list_modules_for)) + "\n")
        return 0
    plan = guard_subject_plan(Path(args.root).resolve(), args.base, args.head, args.labels)
    plan["frontend_only"] = is_frontend_only(plan, args.base_ref)
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(plan, indent=2, sort_keys=True), encoding="utf-8")
    if args.github_output:
        write_frontend_only_output(args.github_output, plan["frontend_only"])
    text = guard_plan_summary(plan)
    if args.summary_out:
        with open(args.summary_out, "a", encoding="utf-8") as handle:
            handle.write(text)
    sys.stdout.write(text)
    logger.info("guard subjects report: %d would skip", len(plan["would_skip"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
