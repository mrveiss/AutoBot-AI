#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Fail when a workflow's path filter drifts from the canonical set (#12986).

The backend-Python path list was duplicated seven times across six workflows
with no source of truth. Adding a backend directory meant remembering all seven
places, and a miss was **silent**: the gate simply stopped running on the new
path. Nothing failed, the coverage just quietly shrank -- and for `api-wiring`
and `startup-import-smoke`, both required contexts, that is a blocking check
that no longer blocks anything on the paths it forgot.

`.github/filters/backend-python-paths.yml` now defines the set once. A
`changes` job's dorny/paths-filter step can load that file by path and needs no
policing. A workflow's ``on.push.paths`` / ``on.pull_request.paths`` trigger
cannot: GitHub offers no include mechanism for event path filters, so those
copies are unavoidable. This guard is what stops them being *silent*.

#18208 MOVED THE FILTERS' CONSUMER. ci.yml has one `changes` job that loads every file in
`.github/filters/`, and no `on.*.paths` of its own, so the per-workflow `paths:` copies of the
canonical sets that this guard policed (security, ai-security-review, startup-import-smoke,
api-wiring, code-quality, verify-generated-types) no longer exist. What is left to police:
the two workflows that still carry a literal copy (``INLINE_CONSUMERS``), the one filter key in
`gate-paths.yml` that is a copy of the canonical set (``FILTER_KEY_COPIES``), and the
shared-tree watchers, which are filter KEYS now rather than workflow triggers.

TWO CANONICAL SETS, ONE CONTRACT. #15608 extracted a second one --
`.github/filters/code-quality-paths.yml`, the path list for the REQUIRED
``code-quality`` context -- for the same reason plus one more: its complement
shim has to resolve the identical set by reference, or a shim that believes
nothing changed while the gate believes otherwise publishes green for an audit
that never ran. Every check below takes the set it polices as an argument, so
the second registration is a table entry rather than a forked copy of the guard.

What it asserts, and why each assertion is phrased as a presence check
---------------------------------------------------------------------

An absent result reads as a clean result, which is the whole failure mode this
family keeps reproducing. So every lookup here proves its target exists before
it can pass:

* the canonical file parses and its key is a non-empty list of strings;
* every declared workflow file exists;
* every declared location resolves to a real ``paths:`` list in that file --
  a restructure or rename strands the declaration LOUDLY rather than exempting
  it silently;
* every declared location is a superset of the canonical set;
* every workflow whose dorny step loads either canonical file is declared here
  (reverse check: a new consumer cannot arrive undeclared);
* every filter in ``SHARED_TREE_WATCHERS`` still names the shared tree (#14885).
  Those filters deliberately keep a per-product split the canonical set would
  erase, so they cannot be policed by the superset check above -- but the one
  entry they all need is the one whose absence made a REQUIRED context report
  green over work that never ran;
* ``api-wiring.yml`` still has NO ``pull_request.paths`` (#12934). That absence
  is deliberate -- a path-filtered required check never reports and deadlocks
  the pull request -- and it is exactly the kind of asymmetry a later
  "tidy the filters into uniformity" pass would erase. Asserting the absence
  keeps it from being tidied back into a deadlock.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

CANONICAL_FILE = Path(".github/filters/backend-python-paths.yml")
CANONICAL_KEY = "backend-python"

WORKFLOWS = Path(".github/workflows")
FILTERS_DIR = Path(".github/filters")

# workflow filename -> event names whose `paths:` must carry the canonical set.
#
# This table is the declaration of intent. A workflow is either here, with the
# events that mean "backend Python changed", or in NOT_CONSUMERS below with the
# reason it is not. There is no third state, so nothing falls off the list by
# being forgotten.
#
# Empty since a push to main started no CI (owner rule 2026-12-09): phase_validation.yml, the last
# inline copy, lost its `on.push.paths` and is selected by the satellite key (FILTER_KEY_COPIES).
INLINE_CONSUMERS: dict[str, tuple[str, ...]] = {}

# Filter files whose KEYS are literal copies of the canonical set (#18208). A key here must
# contain every canonical entry, exactly as an `on.*.paths` copy above must. `security_scope` is
# what security.yml's `on.pull_request.paths` used to be: GitHub cannot include a file in an event
# path filter, and dorny cannot include a key from another file either.
#
# filter file name -> keys
FILTER_KEY_COPIES: dict[str, tuple[str, ...]] = {
    "gate-paths.yml": ("security_scope",),
    # The satellite copy of the canonical set for phase_validation.yml, whose `pull_request.paths` it
    # replaced (#20825): fan-out dispatches that workflow from this key alone.
    "satellite-paths.yml": ("phase_validation",),
}

# Workflows that name a backend-Python directory but are deliberately NOT
# consumers of the canonical set. Recorded so a reader can see they were
# considered rather than missed.
NOT_CONSUMERS: dict[str, str] = {
    "phase_validation.yml": (
        "dispatched by the stack fan-out from the `phase_validation` key of satellite-paths.yml, which "
        "FILTER_KEY_COPIES keeps equal to the canonical set; it declares no `on.*.paths` of its own "
        "since a push to main starts no CI (owner rule 2026-12-09)."
    ),
    "ci.yml": (
        "the one workflow whose `changes` job loads this file by path (#18208). It declares NO "
        "`paths:` of its own, deliberately -- a workflow that publishes required contexts and "
        "filters its trigger never starts on the pull requests it is meant to gate -- so there is "
        "no inline list to keep in step with the canonical set. REQUIRED_ABSENT_PATHS asserts the "
        "absence."
    ),
    "llm-optimization-real-torch.yml": (
        "a narrow, non-required lane (#13049, #19170) that runs three "
        "llm_shared/optimization oracle tests against real CPU torch. Its `paths:` "
        "is the import-time closure of those tests (llm_shared plus the specific "
        "autobot_shared modules they load), not 'backend Python changed', so the "
        "canonical set would run a 20-minute torch install on unrelated changes. "
        "It is not a required context, so path-filtering it cannot deadlock a PR."
    ),
}

# ── a second canonical set: `code-quality`'s path list (#15608) ──────────────
#
# Same contract, different path family. `code-quality` is the most heavily
# relied-upon required context in the repo and its list used to live INLINE in
# the `changes` job. #15608 extracted it so the complement shim publishing the
# same context could read the set by reference instead of carrying a copy that
# drifts -- and the drift direction is the dangerous one: a shim that believes
# nothing changed while the gate believes otherwise publishes green for an audit
# that never ran.
#
# The `on.push.paths` copy is the one GitHub gives no include mechanism for, so
# it is policed here exactly like the backend-Python inline copies above.
CODE_QUALITY_FILE = Path(".github/filters/code-quality-paths.yml")
CODE_QUALITY_KEY = "backend"  # unique across .github/filters/ (repo_tests/filter_keys_are_unique_18208_test.py)

# Nothing carries a literal copy any more: code-quality.yml's `on.push.paths` went with the
# workflow (#18208). The table stays, empty, so a future copy is a table entry and not a new guard.
CODE_QUALITY_INLINE_CONSUMERS: dict[str, tuple[str, ...]] = {}

CODE_QUALITY_NOT_CONSUMERS: dict[str, str] = {
    "ci.yml": (
        "its one `changes` job loads this file by path (#18208) and publishes the REQUIRED "
        "'code-quality' context from an `if: always()` gate. It declares no `paths:`, so there is "
        "no inline list to keep in step with the canonical set."
    ),
}

# The shared-Python prefix, derived from the canonical set rather than retyped.
# Hardcoding it here would be a second source of truth for the very thing this
# guard exists to keep singular.
SHARED_TREE_PREFIX = "autobot_shared/"

# Filters that cannot adopt the canonical set but must still watch the shared
# tree (#14885).
#
# `verify-generated-types` is a REQUIRED context whose real work self-skipped on
# an autobot_shared-only change, while BOTH generated api.ts files depend on
# that tree: autobot_shared/user_management/schemas/user.py is the sole
# definition of the user schemas both backends re-export, and
# autobot_shared/openapi_schema.normalize_pattern_anchors rewrites both
# published specs. A required check reporting green over work that never ran is
# the #12986 defect class; the per-product split is why it cannot be closed by
# adopting the canonical list.
#
# filter file name -> dorny filter keys that must name it. These were workflow triggers AND inline
# filter keys of verify-generated-types.yml; the workflow is a reusable body of ci.yml now and the
# keys live in gate-paths.yml (#18208), so keys are all that is left to watch.
SHARED_TREE_WATCHERS: dict[str, tuple[str, ...]] = {
    "gate-paths.yml": ("types", "slm_types"),
}

# `paths:` on these events must stay ABSENT for these workflows (#12934). ci.yml has no `pull_request`
# trigger since #20825 (the PR coordinator dispatches it), so the events left to police are the two
# that still start it.
_CI_ABSENCE_REASON = (
    "#12934: a path-filtered required check never triggers, and an absent required context is "
    "treated as unsatisfied rather than passed, so the pull request is permanently blocked. Which "
    "gates have work is decided by the `changes` job instead."
)
REQUIRED_ABSENT_PATHS: dict[str, tuple[tuple[str, ...], str]] = {
    "ci.yml": (("merge_group", "workflow_dispatch"), _CI_ABSENCE_REASON),
}


def _load_yaml(path: Path) -> dict:
    """Parse *path*, or die. A file that will not parse is not a pass."""
    if not path.is_file():
        sys.exit(f"FATAL: {path} does not exist — refusing to report clean on a scope that is not there")
    try:
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        sys.exit(f"FATAL: {path} is not parseable YAML: {exc}")
    if not isinstance(parsed, dict):
        sys.exit(f"FATAL: {path} did not parse to a mapping — refusing to report clean")
    return parsed


def canonical_paths(canonical_file: Path = CANONICAL_FILE, key: str = CANONICAL_KEY) -> list[str]:
    """The canonical set, flattened. Dies rather than returning an empty set."""
    entry = _load_yaml(canonical_file).get(key)
    if not isinstance(entry, list) or not entry:
        sys.exit(f"FATAL: {canonical_file} has no non-empty '{key}' list — nothing to enforce")
    flat = [item for item in entry if isinstance(item, str)]
    if len(flat) != len(entry):
        sys.exit(f"FATAL: '{key}' in {canonical_file} must be a flat list of strings")
    return flat


def _on_block(parsed: dict, path: Path) -> dict:
    """Return the workflow's `on:` mapping.

    PyYAML resolves the bare key ``on`` to the boolean ``True`` (YAML 1.1),
    so a plain ``parsed["on"]`` lookup returns nothing and every check below
    would pass over an unread file.
    """
    block = parsed.get(True, parsed.get("on"))
    if not isinstance(block, dict):
        sys.exit(f"FATAL: {path} has no usable `on:` mapping — refusing to report clean")
    return block


def _event_paths(parsed: dict, path: Path, event: str) -> list[str] | None:
    """`paths:` for *event*, or None when the event declares none."""
    block = _on_block(parsed, path).get(event)
    if not isinstance(block, dict):
        sys.exit(f"FATAL: {path} declares no `on.{event}:` mapping, but the guard's table says it should")
    paths = block.get("paths")
    if paths is None:
        return None
    if not isinstance(paths, list):
        sys.exit(f"FATAL: {path} `on.{event}.paths` is not a list")
    return [p for p in paths if isinstance(p, str)]


def _filter_sources(parsed: dict) -> list:
    """Every raw dorny `filters` value in *parsed*.

    Values are returned raw (possibly absent or non-string) so each caller keeps its own fatal on a
    malformed one. Before #18208 a workflow could also hand its source to the reusable
    `_changes.yml`; that workflow is gone (repo_tests/one_paths_filter_job_15360_test.py asserts no
    caller remains).
    """
    sources: list = []
    for job in (parsed.get("jobs") or {}).values():
        if not isinstance(job, dict):
            continue
        for step in job.get("steps") or []:
            if isinstance(step, dict) and "dorny/paths-filter" in str(step.get("uses", "")):
                sources.append((step.get("with") or {}).get("filters"))
    return sources


def _loads_canonical_file(parsed: dict, canonical_file: Path = CANONICAL_FILE) -> bool:
    """True when any filter source in *parsed* reads *canonical_file*."""
    return any(str(raw if raw is not None else "").strip() == str(canonical_file) for raw in _filter_sources(parsed))


def check_inline_consumers(
    canonical: list[str],
    consumers: dict[str, tuple[str, ...]] = INLINE_CONSUMERS,
) -> tuple[list[str], int]:
    """Every declared inline copy must contain the whole canonical set."""
    failures: list[str] = []
    checked = 0
    for name, events in consumers.items():
        workflow = WORKFLOWS / name
        parsed = _load_yaml(workflow)
        for event in events:
            paths = _event_paths(parsed, workflow, event)
            if paths is None:
                failures.append(f"{workflow}: `on.{event}` declares no `paths:` at all, but is a declared consumer")
                continue
            missing = [p for p in canonical if p not in paths]
            checked += 1
            if missing:
                failures.append(f"{workflow}: `on.{event}.paths` is missing {missing}")
            else:
                print(
                    f"  OK     {workflow} on.{event}.paths carries all {len(canonical)} canonical entries"
                )  # noqa: print
    return failures, checked


def _declared_event_paths(parsed: dict, path: Path, event: str) -> tuple[bool, list[str] | None]:
    """(declared, paths) for *event*. An event written bare (`merge_group:`) parses to None and is declared."""
    block = _on_block(parsed, path)
    if event not in block:
        return False, None
    entry = block[event]
    if not isinstance(entry, dict) or entry.get("paths") is None:
        return True, None
    return True, [p for p in entry["paths"] if isinstance(p, str)]


def check_required_absences() -> list[str]:
    """An absence that is load-bearing has to be asserted, not assumed."""
    failures: list[str] = []
    for name, (events, reason) in REQUIRED_ABSENT_PATHS.items():
        workflow = WORKFLOWS / name
        parsed = _load_yaml(workflow)
        for event in events:
            declared, paths = _declared_event_paths(parsed, workflow, event)
            if not declared:
                failures.append(f"{workflow}: declares no `on.{event}`, but the guard's table says it should")
            elif paths is not None:
                failures.append(f"{workflow}: `on.{event}.paths` must stay ABSENT. {reason}")
            else:
                print(f"  OK     {workflow} on.{event} has no `paths:` filter, as required")  # noqa: print
    return failures


def check_no_undeclared_consumer(
    canonical_file: Path = CANONICAL_FILE,
    declared: frozenset[str] | None = None,
) -> list[str]:
    """A workflow that loads the canonical file must be declared, either way."""
    failures: list[str] = []
    known = frozenset(INLINE_CONSUMERS) | frozenset(NOT_CONSUMERS) if declared is None else declared
    for workflow in sorted(WORKFLOWS.glob("*.yml")):
        if workflow.name in known:
            continue
        if _loads_canonical_file(_load_yaml(workflow), canonical_file):
            failures.append(
                f"{workflow}: loads {canonical_file} but is not declared in INLINE_CONSUMERS or NOT_CONSUMERS. "
                "Add it, so its event triggers are policed too."
            )
    return failures


def shared_tree_paths(canonical: list[str]) -> list[str]:
    """Canonical entries under the shared tree. Dies rather than returning [].

    An empty derivation would make every SHARED_TREE_WATCHERS assertion below
    vacuously true — a guard that checks nothing is silent in exactly the same
    way as a guard over a clean tree.
    """
    shared = [p for p in canonical if p.startswith(SHARED_TREE_PREFIX)]
    if not shared:
        sys.exit(
            f"FATAL: the canonical '{CANONICAL_KEY}' set names nothing under "
            f"{SHARED_TREE_PREFIX!r} — SHARED_TREE_WATCHERS would assert nothing"
        )
    return shared


def check_filter_key_copies(canonical: list[str]) -> tuple[list[str], int]:
    """A filter key that is a literal copy of the canonical set must contain all of it (#18208)."""
    failures: list[str] = []
    checked = 0
    for name, keys in FILTER_KEY_COPIES.items():
        path = FILTERS_DIR / name
        parsed = _load_yaml(path)
        if not keys:
            failures.append(f"{path}: declared in FILTER_KEY_COPIES with no keys -- the table is stale")
            continue
        for key in keys:
            entries = parsed.get(key)
            if not isinstance(entries, list):
                failures.append(f"{path}: filter '{key}' is absent or is not a list -- the table is stale")
                continue
            missing = [p for p in canonical if p not in _flatten(entries)]
            checked += 1
            if missing:
                failures.append(f"{path}: filter '{key}' is missing {missing}")
            else:
                print(f"  OK     {path} filter '{key}' carries all {len(canonical)} canonical entries")  # noqa: print
    return failures, checked


def _flatten(entries: list) -> list[str]:
    out: list[str] = []
    for item in entries:
        out.extend(_flatten(item) if isinstance(item, list) else [item] if isinstance(item, str) else [])
    return out


def check_shared_tree_watchers(canonical: list[str]) -> tuple[list[str], int]:
    """Per-product filters that keep their split must still watch the shared tree."""
    shared = shared_tree_paths(canonical)
    failures: list[str] = []
    checked = 0
    for name, keys in SHARED_TREE_WATCHERS.items():
        path = FILTERS_DIR / name
        # Per ENTRY, not just per table. An entry with no keys contributes nothing to `checked`
        # and validates nothing, while the other entries keep the global total non-zero -- so the
        # run would report success over a file this table claims to police. That is the same
        # "an empty result reads as a clean result" shape the global check already guards
        # against, one level down.
        if not keys:
            failures.append(
                f"{path}: declared in SHARED_TREE_WATCHERS with no filter keys "
                "-- the table is stale; it would assert nothing about this file"
            )
            continue
        block = _load_yaml(path)
        for key in keys:
            entries = block.get(key)
            if not isinstance(entries, list):
                failures.append(f"{path}: filter '{key}' is absent or is not a list -- the table is stale")
                continue
            missing = [p for p in shared if p not in _flatten(entries)]
            checked += 1
            if missing:
                failures.append(f"{path}: filter '{key}' is missing {missing}")
            else:
                print(f"  OK     {path} filter '{key}' watches the shared tree")  # noqa: print
    return failures, checked


def check_code_quality_set() -> tuple[list[str], int]:
    """The second canonical set (#15608), through the same two checks.

    Its own function rather than more lines in ``main``: a second registration
    must cost a table entry and one call, or the next one gets folded in by
    copy-paste and the two sets stop being policed the same way.
    """
    code_quality = canonical_paths(CODE_QUALITY_FILE, CODE_QUALITY_KEY)
    print(  # noqa: print
        f"check-workflow-path-filters: canonical '{CODE_QUALITY_KEY}' in "
        f"{CODE_QUALITY_FILE} = {len(code_quality)} entries\n"
    )
    failures, checked = check_inline_consumers(code_quality, CODE_QUALITY_INLINE_CONSUMERS)
    failures += check_no_undeclared_consumer(
        CODE_QUALITY_FILE,
        frozenset(CODE_QUALITY_INLINE_CONSUMERS) | frozenset(CODE_QUALITY_NOT_CONSUMERS),
    )
    return failures, checked


def check_declarations_resolve() -> list[str]:
    """Every declared workflow and filter file must exist.

    An allowlist entry naming a moved file exempts nothing and does it
    silently, so the table has to be checked against the tree.
    """
    workflows = (
        set(INLINE_CONSUMERS)
        | set(NOT_CONSUMERS)
        | set(REQUIRED_ABSENT_PATHS)
        | set(CODE_QUALITY_INLINE_CONSUMERS)
        | set(CODE_QUALITY_NOT_CONSUMERS)
    )
    filters = set(FILTER_KEY_COPIES) | set(SHARED_TREE_WATCHERS)
    stale = [
        f"{WORKFLOWS / name}: declared in this guard's table but does not exist -- the table is stale"
        for name in sorted(workflows)
        if not (WORKFLOWS / name).is_file()
    ]
    stale += [
        f"{FILTERS_DIR / name}: declared in this guard's table but does not exist -- the table is stale"
        for name in sorted(filters)
        if not (FILTERS_DIR / name).is_file()
    ]
    return stale


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("filenames", nargs="*", help="ignored; the whole filter set is always checked")
    parser.parse_args(argv)

    canonical = canonical_paths()
    print(f"check-workflow-path-filters: canonical '{CANONICAL_KEY}' = {canonical}\n")  # noqa: print

    failures = check_declarations_resolve()
    if failures:  # a stale table cannot be used to judge anything else
        for failure in failures:
            print(f"  FAIL   {failure}")  # noqa: print
        return 1

    inline_failures, inline_checked = check_inline_consumers(canonical)
    failures += inline_failures
    copy_failures, copy_checked = check_filter_key_copies(canonical)
    failures += copy_failures
    shared_failures, shared_checked = check_shared_tree_watchers(canonical)
    failures += shared_failures
    failures += check_required_absences()
    failures += check_no_undeclared_consumer()

    cq_failures, _ = check_code_quality_set()
    failures += cq_failures

    checked = inline_checked + copy_checked
    # INLINE_CONSUMERS is legitimately empty (no workflow filters a trigger on the set any more).
    if copy_checked == 0 or shared_checked == 0:
        print(  # noqa: print
            f"\n  FAIL   {copy_checked} filter-key copie(s) "
            f"and {shared_checked} shared-tree watcher(s) were checked -- a zero on any side "
            "means the guard scanned nothing"
        )
        return 1

    for name, reason in sorted({**NOT_CONSUMERS, **CODE_QUALITY_NOT_CONSUMERS}.items()):
        print(f"  NOTE   {WORKFLOWS / name} is deliberately not a consumer: {reason}")  # noqa: print

    if not failures:
        print(  # noqa: print
            f"\ncheck-workflow-path-filters: {checked} inline path list(s) match their "
            f"canonical set, {shared_checked} shared-tree watcher(s) still name it"
        )
        return 0

    print(f"\ncheck-workflow-path-filters: {len(failures)} drift(s)\n")  # noqa: print
    for failure in failures:
        print(f"  FAIL   {failure}")  # noqa: print
    print(  # noqa: print
        f"\nThe canonical sets live in {CANONICAL_FILE} and {CODE_QUALITY_FILE}. GitHub has\n"
        "no include mechanism for event path filters, so a `paths:` trigger must repeat\n"
        "one of them literally —\n"
        "this guard exists so that repetition drifts LOUDLY instead of silently\n"
        "shrinking a gate's coverage.\n"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
