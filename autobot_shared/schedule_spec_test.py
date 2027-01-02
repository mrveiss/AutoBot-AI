# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18432: the next runs of a schedule, and which schedules are refused."""

from datetime import datetime, timezone

import pytest

from autobot_shared.schedule_spec import ScheduleError, check_schedule_spec, next_runs

_RIGA = "Europe/Riga"
_LAST_DAY = "FREQ=MONTHLY;BYMONTHDAY=28,29,30,31;BYSETPOS=-1;BYHOUR=9;BYMINUTE=0"


def _utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=timezone.utc)


def _spec(kind: str, value: str, zone: str = _RIGA) -> dict:
    return {"kind": kind, "timezone": zone, {"cron": "cron", "calendar": "rrule", "once": "at"}[kind]: value}


def _runs(spec: dict, after: datetime, count: int = 1) -> list[datetime]:
    return [run.astimezone(timezone.utc) for run in next_runs(spec, after, count)]


@pytest.mark.parametrize(
    ("kind", "value"),
    [("cron", "0 9 * * *"), ("calendar", "FREQ=DAILY;BYHOUR=9;BYMINUTE=0"), ("once", "2027-06-02T09:00")],
)
def test_each_kind_runs_at_the_wall_time_of_its_zone(kind: str, value: str) -> None:
    assert _runs(_spec(kind, value), _utc(2027, 6, 1, 12)) == [_utc(2027, 6, 2, 6)]


@pytest.mark.parametrize("rrule", [_LAST_DAY, "FREQ=MONTHLY;BYMONTHDAY=31;BYHOUR=9;BYMINUTE=0"])
def test_day_31_runs_on_the_last_day_of_february_and_april(rrule: str) -> None:
    runs = _runs(_spec("calendar", rrule, "UTC"), _utc(2027, 1, 31, 12), 3)
    assert runs == [_utc(2027, 2, 28, 9), _utc(2027, 3, 31, 9), _utc(2027, 4, 30, 9)]


def test_day_31_in_a_leap_year_runs_on_29_february() -> None:
    assert _runs(_spec("calendar", _LAST_DAY, "UTC"), _utc(2028, 2, 1)) == [_utc(2028, 2, 29, 9)]


@pytest.mark.parametrize(
    ("rrule", "expected"),
    [
        ("FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30;BYHOUR=9;BYMINUTE=0", _utc(2027, 2, 28, 9)),
        ("FREQ=YEARLY;BYMONTH=2;BYDAY=5MO;BYHOUR=9;BYMINUTE=0", _utc(2044, 2, 29, 9)),
        ("FREQ=YEARLY;BYYEARDAY=60;BYHOUR=9;BYMINUTE=0", _utc(2027, 3, 1, 9)),
    ],
)
def test_rules_the_library_expands(rrule: str, expected: datetime) -> None:
    assert _runs(_spec("calendar", rrule, "UTC"), _utc(2027, 1, 2)) == [expected]


@pytest.mark.parametrize(
    ("kind", "value"),
    [("cron", "30 3 * * *"), ("calendar", "FREQ=DAILY;BYHOUR=3;BYMINUTE=30"), ("once", "2027-03-28T03:30")],
)
def test_a_time_that_does_not_exist_runs_once_moved_forward(kind: str, value: str) -> None:
    # Riga jumps from 03:00 to 04:00 on 28 March 2027: 03:30 runs at 04:30 (+03:00).
    assert _runs(_spec(kind, value), _utc(2027, 3, 27, 12)) == [_utc(2027, 3, 28, 1, 30)]


def test_a_time_that_exists_twice_runs_once_at_the_earlier_instant() -> None:
    spec = _spec("cron", "30 3 * * *")
    assert _runs(spec, _utc(2027, 10, 30, 12), 2) == [_utc(2027, 10, 31, 0, 30), _utc(2027, 11, 1, 1, 30)]
    # Asked during the repeated hour, it does not run a second time that day.
    assert _runs(spec, _utc(2027, 10, 31, 1)) == [_utc(2027, 11, 1, 1, 30)]


def test_moved_times_do_not_repeat_or_reorder_the_ones_after_the_gap() -> None:
    runs = _runs(_spec("cron", "*/30 * * * *"), _utc(2027, 3, 28, 0, 40), 3)
    assert runs == [_utc(2027, 3, 28, 1), _utc(2027, 3, 28, 1, 30), _utc(2027, 3, 28, 2)]


def test_a_past_one_off_has_no_next_run() -> None:
    assert _runs(_spec("once", "2027-01-01T09:00"), _utc(2027, 6, 1)) == []


@pytest.mark.parametrize(
    ("spec", "code"),
    [
        (_spec("cron", "0 9 * * 5L"), "schedule.cron_extension_unsupported"),
        (_spec("cron", "0 9 * * 1#2"), "schedule.cron_extension_unsupported"),
        (_spec("cron", "0 0 9 * * *"), "schedule.invalid_cron"),
        (_spec("cron", "0 0 30 2 *"), "schedule.invalid_cron"),
        (_spec("cron", "0 9 * * *", "Mars/Base"), "schedule.invalid_timezone"),
        (_spec("once", "2020-01-01T09:00"), "schedule.once_in_past"),
        (_spec("once", "2027-02-30T09:00"), "schedule.invalid_once"),
        (_spec("calendar", "FREQ=SECONDLY;BYHOUR=1;BYMINUTE=0"), "schedule.invalid_rrule"),
        (_spec("calendar", "FREQ=DAILY;COUNT=0;BYHOUR=9;BYMINUTE=0"), "schedule.invalid_rrule"),
        (_spec("calendar", "FREQ=DAILY;INTERVAL=2;BYHOUR=9;BYMINUTE=0"), "schedule.invalid_rrule"),
        (_spec("calendar", "DTSTART=20270101;FREQ=DAILY;BYHOUR=9;BYMINUTE=0"), "schedule.invalid_rrule"),
        (_spec("calendar", "FREQ=DAILY;BYHOUR=9;BYMINUTE=0,1,2,3,4,5,6,7,8,9,10,11,12"), "schedule.invalid_rrule"),
        (_spec("calendar", "FREQ=DAILY;UNTIL=20200101;BYHOUR=9;BYMINUTE=0"), "schedule.invalid_rrule"),
        (_spec("calendar", "FREQ=MONTHLY;BYDAY=MO;BYSETPOS=9;BYHOUR=9;BYMINUTE=0"), "schedule.invalid_rrule"),
        (
            _spec("calendar", "FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30;BYDAY=MO;BYHOUR=9;BYMINUTE=0"),
            "schedule.invalid_rrule",
        ),
        (_spec("once", "9999-12-31T23:59", "America/New_York"), "schedule.invalid_once"),
        (_spec("once", "0001-01-01T00:00"), "schedule.invalid_once"),
    ],
)
def test_a_schedule_that_cannot_run_is_refused(spec: dict, code: str) -> None:
    with pytest.raises(ScheduleError) as refused:
        check_schedule_spec(spec, _utc(2027, 1, 2))
    assert refused.value.code == code
