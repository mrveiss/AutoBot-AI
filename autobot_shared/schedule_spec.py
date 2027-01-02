# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The next runs of a schedule: one function for the scheduler and the preview (#18432).

A spec is ``{"kind": "cron" | "calendar" | "once", "timezone": <IANA name>, "cron" | "rrule" | "at"}``.
Times are wall-clock times in the spec's zone. Daylight saving, the same for every kind:

* a time that does not exist (clocks forward) runs once, moved forward by the gap;
* a time that exists twice (clocks back) runs once, at the earlier instant.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Mapping, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from autobot_shared.cron_expression import CRON_FIELD_COUNT, INVALID_CRON_ERROR_CODE
from autobot_shared.schedule_rrule import calendar_walls

_ONCE_FORMAT = "%Y-%m-%dT%H:%M"
_CRON_NAMES = re.compile(r"MON|TUE|WED|THU|FRI|SAT|SUN|JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC", re.I)
#: Letters left after the names (L, W, H, R) and ``#`` / ``?`` are extensions of standard cron.
_CRON_EXTENSION = re.compile(r"[A-Za-z#?]")


class ScheduleError(ValueError):
    """A refused schedule, carried as a stable code the client translates."""

    def __init__(self, code: str, params: Optional[dict[str, str]] = None) -> None:
        super().__init__(code)
        self.code = code
        self.params = params or {}


def schedule_zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ScheduleError("schedule.invalid_timezone") from exc


def _instant(wall: datetime, zone: ZoneInfo) -> tuple[datetime, bool]:
    """The UTC instant of a wall time (fold=0), and whether that wall time exists in the zone."""
    instant = wall.replace(tzinfo=zone).astimezone(timezone.utc)
    return instant, instant.astimezone(zone).replace(tzinfo=None) == wall


def _offset(moment: datetime, zone: ZoneInfo) -> timedelta:
    return moment.astimezone(zone).utcoffset() or timedelta()


def _start_wall(after: datetime, zone: ZoneInfo) -> datetime:
    """The wall time to search from: earlier by the gap when the clocks went forward in the last day."""
    gap = _offset(after, zone) - _offset(after - timedelta(days=1), zone)
    return after.astimezone(zone).replace(tzinfo=None) - max(gap, timedelta())


def _cron_walls(cron: str, start: datetime) -> Iterator[datetime]:
    from croniter import croniter  # type: ignore[import-untyped]  # lazy: the app imports without it (#12439)

    walker = croniter(cron, start)
    while True:
        yield walker.get_next(datetime)


def _walls(spec: Mapping[str, Any], start: datetime) -> Iterator[datetime]:
    if spec["kind"] == "cron":
        return _cron_walls(spec["cron"], start)
    return calendar_walls(spec["rrule"], start)


def _collect(walls: Iterator[datetime], zone: ZoneInfo, after: datetime, count: int) -> list[datetime]:
    """The first *count* instants after *after*; a moved-forward time can overtake the ones behind it."""
    found: set[datetime] = set()
    for wall in walls:
        instant, exists = _instant(wall, zone)
        if instant <= after:
            continue
        found.add(instant)
        if exists and len(found) >= count and instant >= sorted(found)[count - 1]:
            break
    return [instant.astimezone(zone) for instant in sorted(found)[:count]]


def next_runs(spec: Mapping[str, Any], after: datetime, count: int = 1) -> list[datetime]:
    """Up to *count* runs of *spec* strictly after the aware datetime *after*, in the spec's zone.

    An unusable stored cron or rule raises ValueError, as croniter does.
    """
    zone = schedule_zone(spec["timezone"])
    if spec["kind"] == "once":
        try:
            instant, _ = _instant(datetime.strptime(spec["at"], _ONCE_FORMAT), zone)
            return [instant.astimezone(zone)] if instant > after else []
        except OverflowError as exc:  # the first or last day there is, pushed past it by the zone
            raise ValueError(spec["at"]) from exc
    return _collect(_walls(spec, _start_wall(after, zone)), zone, after, count)


def _check_cron(cron: str) -> None:
    """Standard five-field cron only."""
    from croniter import croniter  # type: ignore[import-untyped]  # lazy, as above

    fields = cron.split()
    if len(fields) != CRON_FIELD_COUNT:
        raise ScheduleError(INVALID_CRON_ERROR_CODE)
    for token in fields:
        if _CRON_EXTENSION.search(_CRON_NAMES.sub("", token)):
            raise ScheduleError("schedule.cron_extension_unsupported", {"token": token})
    if not croniter.is_valid(cron):
        raise ScheduleError(INVALID_CRON_ERROR_CODE)


_INVALID_CODE = {"cron": INVALID_CRON_ERROR_CODE, "calendar": "schedule.invalid_rrule", "once": "schedule.invalid_once"}


def check_schedule_spec(spec: Mapping[str, Any], now: datetime) -> None:
    """Refuse a new spec that is malformed or would never run; ScheduleError carries the code."""
    schedule_zone(spec["timezone"])
    if spec["kind"] == "cron":
        _check_cron(spec["cron"])
    try:
        runs = next_runs(spec, now, 1)
    except ScheduleError:
        raise
    except ValueError as exc:
        raise ScheduleError(_INVALID_CODE[spec["kind"]]) from exc
    if not runs:
        raise ScheduleError("schedule.once_in_past" if spec["kind"] == "once" else _INVALID_CODE[spec["kind"]])
