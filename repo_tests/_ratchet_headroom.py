# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Headroom of every absolute ratchet on the tree that lands (#17925).

A pull request's CI tests base-plus-itself; a landing stack run tests main plus up to eight pull requests, which IS
the tree that lands. An absolute reach declaration (a pinned ``floor=``) has a ceiling, ``floor + skips + growth``:
past it the declaration is stale and the next run on main goes red for a condition no later pull request caused. A pin
with ``growth`` that the base commit can bound is only a lower limit (#23800) and has no ceiling. This
module measures that margin on the stack tip so ``headroom 0`` is visible before it becomes ``headroom -1``.

The verdicts differ at each step: one under the ceiling is OK, exactly at it is AT_CEILING (reported, still passing),
one over it is WOULD_BREACH when the base was within it (this tree is what crosses the line) and ALREADY_BREACHING
when the base was over it too (a condition inherited from base, never blamed on the tip). A declaration with no
absolute ceiling (a fraction, or a floor computed from the base) or one that could not be measured is NOT_EVALUATED
and is named with its reason, never counted as clean.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable

OK = "ok"
AT_CEILING = "at-ceiling"
WOULD_BREACH = "would-breach"
ALREADY_BREACHING = "already-breaching"
NOT_EVALUATED = "not-evaluated"


class Verdict(str, Enum):
    OK = OK
    AT_CEILING = AT_CEILING
    WOULD_BREACH = WOULD_BREACH
    ALREADY_BREACHING = ALREADY_BREACHING
    NOT_EVALUATED = NOT_EVALUATED


@dataclass(frozen=True)
class Headroom:
    name: str
    verdict: Verdict
    count: int | None = None
    ceiling: int | None = None
    base_count: int | None = None
    reason: str = ""

    @property
    def headroom(self) -> int | None:
        return None if self.count is None or self.ceiling is None else self.ceiling - self.count


def ceiling_of(floor: int, skips: int, growth: int) -> int:
    """The largest population an absolute declaration tolerates: past it the floor is stale."""
    return floor + skips + growth


def classify(count: int, ceiling: int, base_count: Callable[[], int]) -> tuple[Verdict, int | None]:
    """The verdict for *count* against *ceiling*; ``base_count`` is read only when the ceiling is crossed."""
    if count < ceiling:
        return Verdict.OK, None
    if count == ceiling:
        return Verdict.AT_CEILING, None
    base = base_count()
    return (Verdict.ALREADY_BREACHING if base > ceiling else Verdict.WOULD_BREACH), base


def _no_ceiling(reach: Any) -> str:
    """Why *reach* has no absolute ceiling, or ``""`` when it has one."""
    if reach.min_fraction is not None:
        return "relative: a fraction of the tree, no absolute ceiling"
    if not reach.pinned_floor:
        return "floor computed from the base: no absolute ceiling"
    if reach.base_bound() is not None:  # the rule Reach.staleness applies: no usable base, the window holds
        return "a lower limit the base takes over from (#23800): no absolute ceiling"
    return ""


def evaluate_reach(reach: Any, root: Path, base_population: Callable[[Any], int]) -> Headroom:
    """The headroom of one declaration on *root*. Never raises for a declaration it merely cannot read."""
    reason = _no_ceiling(reach)
    if reason:
        return Headroom(reach.name, Verdict.NOT_EVALUATED, reason=reason)
    ceiling = ceiling_of(reach.pinned_floor, reach.skips, reach.growth)
    try:
        count = len(reach.population(root))
    except AssertionError as exc:  # ReachDiscoveryError / ReachFloorError: the sweep could not run
        reason = f"sweep failed: {type(exc).__name__}"
        return Headroom(reach.name, Verdict.NOT_EVALUATED, ceiling=ceiling, reason=reason)
    try:
        verdict, base = classify(count, ceiling, lambda: base_population(reach))
    except Exception as exc:  # noqa: BLE001 - BaseUnavailable and its kin: named, and counted as a breach
        reason = f"base unreadable ({type(exc).__name__}), so not cleared of blame"
        return Headroom(reach.name, Verdict.WOULD_BREACH, count, ceiling, reason=reason)
    return Headroom(reach.name, verdict, count, ceiling, base)


def evaluate_all(reaches: Iterable[Any], root: Path, base_population: Callable[[Any], int]) -> list[Headroom]:
    return [evaluate_reach(reach, root, base_population) for reach in reaches]


def import_failure_rows(failures: dict[str, str]) -> list[Headroom]:
    """One NOT_EVALUATED row per guard module that did not import: its declarations are not in the registry."""
    return [
        Headroom(f"module {module}", Verdict.NOT_EVALUATED, reason=f"guard module failed to import: {error}")
        for module, error in sorted(failures.items())
    ]


def breaching_rows(rows: Iterable[Headroom]) -> list[Headroom]:
    """What the landing run fails on: a ceiling this tree crosses. An inherited breach is reported, not failed."""
    return [row for row in rows if row.verdict is Verdict.WOULD_BREACH]


def render(rows: list[Headroom]) -> str:
    """A markdown report: tightest absolute declarations first, then every one that could not be evaluated."""
    evaluated = sorted((r for r in rows if r.verdict is not Verdict.NOT_EVALUATED), key=lambda r: r.headroom or 0)
    skipped = sorted((r for r in rows if r.verdict is Verdict.NOT_EVALUATED), key=lambda r: r.name)
    lines = [
        f"### Ratchet headroom on the landing tree ({len(evaluated)} absolute, {len(skipped)} not evaluated)",
        "",
        "| declaration | verdict | count | ceiling | headroom |",
        "|---|---|---|---|---|",
    ]
    lines += [f"| {r.name} | {r.verdict.value} | {r.count} | {r.ceiling} | {r.headroom} |" for r in evaluated]
    lines += ["", "Not evaluated (no absolute ceiling, or the sweep could not run):", ""]
    lines += [f"- `{r.name}`: {r.reason}" for r in skipped]
    return "\n".join(lines) + "\n"
