# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A pin the base can measure is a lower bound, so ordinary growth never makes it stale (#23800).

The window check refuses a pin a tenth of ``growth`` before the re-pin script may remove it. A guard over a
growing population was therefore red on every PR, was re-pinned, and never reached its computed floor. The
numbers below are the ones observed on ``load-module-one-home-22192``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from repo_tests import _reach_base
from repo_tests._paths import repo_root
from repo_tests._ratchet_base import NIGHTLY_ENV, BaseUnavailable
from repo_tests._reach import REACH_AUDIT_ENV, Reach, ReachFloorError

_ROOT = Path("/nonexistent-root-never-read")
_PIN, _GROWTH = 9869, 300
_IN_THE_BAND = 10149
#: The base population whose computed floor, 9844, is still below the pin.
_BASE = 10144


@pytest.fixture(autouse=True)
def _audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Staleness fails only under the audit; everywhere else it warns (#19282)."""
    monkeypatch.setenv(REACH_AUDIT_ENV, "1")


def _base(monkeypatch: pytest.MonkeyPatch, population: int | None) -> None:
    """The base finds *population* items, or cannot measure the guard at all (None)."""

    def measured(_reach: Reach) -> int:
        if population is None:
            raise BaseUnavailable("new in this PR")
        return population

    monkeypatch.setattr(_reach_base, "base_population", measured)


def _guard(found: int, pin: int = _PIN, growth: int = _GROWTH) -> Reach[int]:
    return Reach(
        name=f"lower-bound::{pin}-of-{found}-g{growth}",
        discover=lambda _root: list(range(found)),
        pinned_floor=pin,
        what="synthetic items",
        growth=growth,
    )


@pytest.mark.parametrize("found", [_IN_THE_BAND, _PIN + _GROWTH, _PIN + _GROWTH + 50])
def test_ordinary_growth_does_not_make_a_measurable_pin_stale(monkeypatch: pytest.MonkeyPatch, found: int) -> None:
    _base(monkeypatch, _BASE)
    guard = _guard(found)
    assert _BASE - _GROWTH < _PIN, "the case that could not be unpinned: the computed floor is below the pin"
    assert guard.staleness(_ROOT) is None
    guard.verify_floor(_ROOT)


@pytest.mark.parametrize("found", [_IN_THE_BAND, _PIN + _GROWTH + 50])
def test_a_guard_the_base_cannot_measure_is_still_checked(monkeypatch: pytest.MonkeyPatch, found: int) -> None:
    _base(monkeypatch, None)
    with pytest.raises(ReachFloorError, match="window against a population"):
        _guard(found).verify_floor(_ROOT)
    _guard(found, pin=found - _GROWTH // 2).verify_floor(_ROOT)


def test_the_effective_floor_is_never_below_the_pin_and_rises_with_the_base(monkeypatch: pytest.MonkeyPatch) -> None:
    for base, expected in ((None, _PIN), (_GROWTH, _PIN), (_BASE, _PIN), (10400, 10100)):
        _base(monkeypatch, base)
        assert _guard(_IN_THE_BAND).effective_floor() == expected, base


def test_a_loss_below_either_bound_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch, _BASE)
    with pytest.raises(ReachFloorError, match=f"floor {_PIN} exceeds"):
        _guard(_PIN - 1).verify_floor(_ROOT)
    _base(monkeypatch, 10400)
    with pytest.raises(ReachFloorError, match="floor 10100, computed from the base commit"):
        _guard(10099).verify_floor(_ROOT)
    _guard(10100).verify_floor(_ROOT)


def test_a_guard_pinned_by_design_is_still_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_reach_base, "base_population", lambda _reach: pytest.fail("a pin by design read the base"))
    guard = _guard(_IN_THE_BAND)
    monkeypatch.setitem(_reach_base.PINNED_BY_DESIGN, guard.name, "a reason")
    with pytest.raises(ReachFloorError, match="bottom 30 of its window"):
        guard.verify_floor(_ROOT)


def test_an_equality_pin_still_asks_for_a_deliberate_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    _base(monkeypatch, 7)
    with pytest.raises(ReachFloorError, match="exceeds the declared allowance"):
        _guard(8, pin=7, growth=0).verify_floor(_ROOT)


def test_every_repin_run_can_read_the_base() -> None:
    """A manual run without a base would raise the pins this rule leaves alone."""
    text = (repo_root() / ".github" / "workflows" / "repin-reach-floors.yml").read_text(encoding="utf-8")
    job = yaml.safe_load(text)["jobs"]["repin"]
    step = next(s for s in job["steps"] if s.get("id") == "repin")
    assert step["env"][NIGHTLY_ENV] == "true"
    assert job["if"] == "github.ref == 'refs/heads/main'", "the variable names main's tip, so no other ref may run"


def test_the_one_base_process_covers_pins_the_base_can_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    bounded, by_design = _guard(_IN_THE_BAND), _guard(_IN_THE_BAND, pin=9870)
    walked: list[str] = []
    monkeypatch.setitem(_reach_base.PINNED_BY_DESIGN, by_design.name, "a reason")
    monkeypatch.setattr("repo_tests._reach.REGISTRY", {r.name: r for r in (bounded, by_design)})
    monkeypatch.setattr(_reach_base, "_measure_at_base", lambda reaches: walked.extend(r.name for r in reaches))
    _reach_base.prefetch_base()
    assert walked == [bounded.name]
