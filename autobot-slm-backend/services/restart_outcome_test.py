# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A restarted service is confirmed, failed or not confirmed; only the first is a success (#24021)."""

import asyncio
from collections import defaultdict
from pathlib import Path

import pytest

from services import restart_outcome as ro

_UP = ro.UnitReading("loaded", "active", "0")
_STARTING = ro.UnitReading("loaded", "activating", "0")
_STOPPED = ro.UnitReading("loaded", "inactive", "0")
_FAILED = ro.UnitReading("loaded", "failed", "0")
_ABSENT = ro.UnitReading("not-found", "inactive", "0")


@pytest.fixture
def systemd(monkeypatch):
    """``readings[unit]``: what each successive look at the unit finds; the last one repeats."""
    readings = {}
    looks = defaultdict(int)

    async def _read(unit):
        seen = readings[unit]
        looks[unit] += 1
        return seen[min(looks[unit], len(seen)) - 1]

    async def _no_wait(_seconds):
        return None

    monkeypatch.setattr(ro, "read_unit", _read)
    monkeypatch.setattr(ro.asyncio, "sleep", _no_wait)
    readings["looks"] = looks
    return readings


def _watch(units, settle=5.0):
    steps = []
    return asyncio.run(ro.watch_units(units, steps, interval=1.0, settle=settle)), steps


def test_a_unit_that_keeps_running_is_confirmed_after_the_settle_time(systemd):
    systemd["a"] = [_STARTING, _UP]
    ok, steps = _watch(["a"])
    assert ok is True
    assert ro.not_confirmed_services(steps) == []
    assert systemd["looks"]["a"] == 6, "one look at once and one per second of the settle time"


def test_a_unit_that_fails_later_than_the_first_look_is_a_failure(systemd):
    systemd["a"] = [_UP, _UP, _FAILED]
    systemd["b"] = [_UP]
    ok, steps = _watch(["b", "a"])
    assert ok is False
    assert "health: a unit entered 'failed' state" in steps


@pytest.mark.parametrize(
    ("readings", "why"),
    [
        ([_STARTING], "unit is 'activating'"),
        ([_UP, ro.UnitReading("loaded", "active", "2")], "had to start it again"),
        ([None], "could not be read"),
        ([_UP, None], "could not be read"),
        ([None, _UP], "could not be read"),
        ([_UP, _STOPPED, _UP], "did not keep running"),
    ],
)
def test_anything_else_is_not_confirmed_and_not_a_failure(systemd, readings, why):
    systemd["a"] = readings
    ok, steps = _watch(["a"])
    assert ok is True, "only a failed unit may roll an update back (#11413)"
    assert ro.not_confirmed_services(steps) == ["a"]
    assert why in steps[-1]


def test_an_absent_optional_unit_is_left_out_but_a_machine_with_none_confirms_nothing(systemd):
    systemd.update(main=[_UP], optional=[_ABSENT])
    ok, steps = _watch(["main", "optional"])
    assert ok is True and ro.not_confirmed_services(steps) == []
    ok, steps = _watch(["optional"])
    assert ok is True and ro.not_confirmed_services(steps) == ["optional"]


def test_only_a_unit_known_to_be_absent_is_left_out(systemd):
    systemd.update(a=[_UP], b=[_ABSENT], c=[None])
    steps = []
    assert asyncio.run(ro.installed_units(["a", "b", "c"], steps)) == ["a", "c"]
    assert steps == ["restart: b is not installed on this machine — skipped"]


def test_the_outcome_of_a_resolve_follows_its_step_log():
    quiet = ro.not_confirmed_step("autobot-backend", "no healthy answer within 60s")
    assert ro.resolve_outcome("autobot-backend", ["pip: ok"], True)[:2] == ("completed", True)
    status, success, message = ro.resolve_outcome("autobot-backend", ["pip: ok", quiet, quiet], True)
    assert (status, success) == (ro.RESOLVE_STATUS_NOT_CONFIRMED, False)
    assert "not confirmed: autobot-backend did not" in message
    assert ro.resolve_outcome("autobot-backend", [quiet], False)[:2] == ("failed", False)
    assert len(ro.RESOLVE_STATUS_NOT_CONFIRMED) <= 20, "the status column is String(20)"


@pytest.mark.parametrize(
    ("returncode", "own", "note"),
    [
        (0, False, None),
        (5, False, None),  # not installed here: the watch says so
        (1, False, "not confirmed"),
        (None, False, "not confirmed"),
        (-15, False, "not confirmed"),
        (0, True, "not confirmed"),
        (1, True, "not confirmed"),
        (-15, True, ro.OWN_RESTART_UNDER_WAY),
        (143, True, ro.OWN_RESTART_UNDER_WAY),
    ],
)
def test_what_a_returned_restart_says(returncode, own, note):
    step = ro.restart_step("autobot-x", returncode, own=own)
    assert (step is None) if note is None else (note in step)


def test_a_restart_that_ends_us_is_no_success_for_a_caller_that_still_answers():
    assert ro.resolve_outcome("autobot_shared", [ro.OWN_RESTART_UNDER_WAY], True)[:2] == ("not_confirmed", False)


def test_a_save_that_fails_stops_the_restart_and_is_said():
    async def _broken(_steps):
        raise RuntimeError("no database")

    async def _go(steps):
        ro.on_own_restart(_broken)
        return await ro.announce_own_restart(steps)

    steps = []
    assert asyncio.run(_go(steps)) is False
    assert ro.not_confirmed_services(steps) == ["the SLM backend"]
    assert asyncio.run(ro.announce_own_restart([])) is True, "a resync without a job has nothing to save"


def test_the_page_knows_the_status() -> None:
    """The page narrows the job status to a list of literals; one it lacks would be a type error there."""
    composable = Path(__file__).resolve().parents[2] / "autobot-slm-frontend" / "src" / "composables" / "useCodeSync.ts"
    assert f"| '{ro.RESOLVE_STATUS_NOT_CONFIRMED}'" in composable.read_text(encoding="utf-8")
