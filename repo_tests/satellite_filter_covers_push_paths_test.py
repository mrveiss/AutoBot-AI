# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A satellite's PR-time filter covers every path its workflow runs on after a merge (#22841).

``.github/filters/satellite-paths.yml`` key K decides whether a pull request dispatches ``K.yml``; the same
workflow's ``on.push.paths`` decides what it runs on after the merge. A push path missing from the key means a
pull request that touches it never runs the check, and the first run is on main. Extra key entries (a broader PR
trigger, the workflow's own file) are intended; only a MISSING entry is the defect.

Out of scope, counted and named: a key whose workflow has no ``push.paths`` (dispatch- or schedule-only, or a
push without paths), and every key of ``satellite-paths-ignore.yml`` (a ``paths-ignore`` list is a negation set,
not an inclusion set, so subset comparison has no meaning there).
"""

from __future__ import annotations

from typing import Any, Dict, List, Set, Tuple

from repo_tests._pr_dispatch import FILTERS, WORKFLOWS, load, triggers

#: Compared keys on the tree today (17 when this guard was written, #22841; 18 with mcp-dxt-pack, #22747). It may only grow: a lower count means the sweep
#: stopped reading workflows, and an empty comparison would pass for any filter.
MIN_COMPARED_KEYS = 18


def _norm(glob: Any) -> str:
    return str(glob).strip().strip("'\"")


def push_paths(doc: Dict[Any, Any]) -> List[str]:
    push = triggers(doc).get("push")
    paths = push.get("paths") if isinstance(push, dict) else None
    return [_norm(p) for p in paths or []]


def missing_globs(key_entries: List[str], paths: List[str]) -> List[str]:
    """The push globs the key does not list (exact string equality after quote normalisation)."""
    have: Set[str] = {_norm(e) for e in key_entries}
    return [p for p in paths if p not in have]


def coverage_gaps(
    filter_doc: Dict[Any, Any], workflows: Dict[str, Dict[Any, Any]]
) -> Tuple[List[Tuple[str, str]], int, List[str]]:
    """(key, missing glob) pairs, the number of keys compared, and the keys skipped for lacking push.paths."""
    gaps: List[Tuple[str, str]] = []
    skipped: List[str] = []
    compared = 0
    for key, entries in sorted(filter_doc.items()):
        paths = push_paths(workflows[key])
        if not paths:
            skipped.append(key)
            continue
        compared += 1
        gaps.extend((key, glob) for glob in missing_globs(entries or [], paths))
    return gaps, compared, skipped


def _tree() -> Tuple[Dict[Any, Any], Dict[str, Dict[Any, Any]]]:
    filter_doc = load(FILTERS / "satellite-paths.yml")
    workflows = {key: load(WORKFLOWS / f"{key}.yml") for key in filter_doc if (WORKFLOWS / f"{key}.yml").is_file()}
    return filter_doc, workflows


def test_every_key_maps_to_an_existing_workflow() -> None:
    filter_doc, workflows = _tree()
    orphans = sorted(set(filter_doc) - set(workflows))
    assert not orphans, f"satellite-paths.yml keys with no .github/workflows/<key>.yml: {orphans}"


def test_every_push_path_is_a_filter_entry() -> None:
    filter_doc, workflows = _tree()
    gaps, compared, _ = coverage_gaps(filter_doc, workflows)
    assert not gaps, "\n".join(
        f"satellite-paths.yml key `{key}` lacks push path {glob!r}: a pull request touching it never runs `{key}.yml`"
        for key, glob in gaps
    )
    assert compared >= MIN_COMPARED_KEYS, f"compared {compared} keys, expected at least {MIN_COMPARED_KEYS}"


def test_skipped_keys_are_named_not_silent() -> None:
    filter_doc, workflows = _tree()
    _, compared, skipped = coverage_gaps(filter_doc, workflows)
    assert compared + len(skipped) == len(filter_doc), "every key is either compared or named as skipped"
    assert all(not push_paths(workflows[key]) for key in skipped)


def test_a_missing_glob_is_reported() -> None:
    workflow = {"on": {"push": {"branches": ["main"], "paths": ["'a/**'", "b.py"]}}}
    gaps, compared, skipped = coverage_gaps({"k": ["a/**", "'c.py'"]}, {"k": workflow})
    assert gaps == [("k", "b.py")] and compared == 1 and skipped == []


def test_a_covering_key_and_a_pathless_workflow_report_nothing() -> None:
    workflow = {"on": {"push": {"paths": ["a/**", "b.py"]}}}
    assert coverage_gaps({"k": ["b.py", "a/**", "extra.py"]}, {"k": workflow}) == ([], 1, [])
    assert coverage_gaps({"k": ["x"]}, {"k": {"on": {"workflow_dispatch": None}}}) == ([], 0, ["k"])
