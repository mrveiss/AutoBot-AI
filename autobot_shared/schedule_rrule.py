# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The RFC 5545 rules a schedule may use, as local wall-clock times (#18432).

``dateutil.rrule`` finds the days; the times of day are put on them here. The stored rule is an RRULE
body without a start, so there is nothing to count from: ``DTSTART``, ``INTERVAL`` above 1 and ``COUNT``
are refused, and the time of day must be written (``BYHOUR``, ``BYMINUTE``).

A day 29-31 that a month does not have runs on that month's last day (``BYMONTHDAY=31`` is not skipped).
"""

from __future__ import annotations

import heapq
import re
from datetime import datetime
from itertools import groupby
from typing import Any, Iterator, Optional

_FREQUENCIES = ("DAILY", "WEEKLY", "MONTHLY", "YEARLY")
_REFUSED_PARTS = ("DTSTART", "COUNT", "BYSECOND", "BYEASTER")
_DAY_PARTS = ("BYDAY", "BYMONTHDAY", "BYYEARDAY", "BYWEEKNO")
_UNTIL = re.compile(r"^\d{8}(T\d{6})?$")
_MAX_MINUTE_VALUES = 12  # at most one run every five minutes
_HORIZON_YEARS = 40  # the rarest gap of a plain rule (a fifth weekday of February) is 40 years
_CYCLE_START = datetime(9599, 1, 1)  # one 400-year calendar cycle before the last year there is


def _split_parts(text: str) -> dict[str, str]:
    parts: dict[str, str] = {}
    for item in text.upper().split(";"):
        name, sep, value = item.partition("=")
        if not sep or not value or name in parts or name in _REFUSED_PARTS or ":" in item:
            raise ValueError(item)
        parts[name] = value
    return parts


def _times(raw: Optional[str], high: int) -> list[int]:
    values = sorted({int(item) for item in (raw or "").split(",")})
    if values[0] < 0 or values[-1] > high:
        raise ValueError(raw)
    return values


def _until(raw: Optional[str]) -> datetime:
    """A floating (local) UNTIL; a date alone means the end of that day."""
    if raw is None:
        return datetime.max
    if not _UNTIL.match(raw):
        raise ValueError(raw)
    if len(raw) == 8:
        return datetime.strptime(raw, "%Y%m%d").replace(hour=23, minute=59)
    return datetime.strptime(raw, "%Y%m%dT%H%M%S")


def _check_shape(parts: dict[str, str], single_time: bool) -> None:
    freq = parts.get("FREQ", "")
    if freq not in _FREQUENCIES or parts.get("INTERVAL", "1") != "1":
        raise ValueError("FREQ/INTERVAL")
    # Without a day part dateutil would take the day from its own start date, which means nothing here.
    if freq != "DAILY" and not any(name in parts for name in _DAY_PARTS):
        raise ValueError(freq)
    if freq == "WEEKLY" and "BYMONTHDAY" in parts:  # RFC 5545 does not allow it
        raise ValueError("BYMONTHDAY")
    if "BYSETPOS" in parts and not single_time:
        raise ValueError("BYSETPOS")


def _day_rules(parts: dict[str, str]) -> list[str]:
    """The rule texts that name the days: one, or several when a day 29-31 has to move to a month's end."""
    days = [int(item) for item in parts.get("BYMONTHDAY", "").split(",") if item]
    moves = any(day >= 29 for day in days) and not set(parts) & {"BYDAY", "BYYEARDAY", "BYWEEKNO", "BYSETPOS"}
    if not moves:
        return [";".join(f"{name}={value}" for name, value in parts.items())]
    month = f";BYMONTH={parts['BYMONTH']}" if "BYMONTH" in parts else ""
    rules = []
    for day in days:
        if day > 31:
            raise ValueError("BYMONTHDAY")
        named = f"{','.join(map(str, range(28, day + 1)))};BYSETPOS=-1" if day >= 29 else str(day)
        rules.append(f"FREQ=MONTHLY{month};BYMONTHDAY={named}")
    return rules


def _library_rule(text: str, dtstart: datetime) -> Any:
    from dateutil.rrule import rrulestr  # type: ignore[import-untyped]  # lazy, like croniter (#12439)

    try:
        return rrulestr(text, dtstart=dtstart)
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError(text) from exc


def _days(texts: list[str], start: datetime) -> Iterator[datetime]:
    """Matching days from the year before *start*, ascending.

    ``until`` only stops dateutil at a day that matches, so a rule that never matches would be walked to
    the year 9999. One calendar cycle at the end of that range tells those apart first.
    """
    first = datetime(max(start.year - 1, 1), 1, 1)
    horizon = datetime(min(start.year + _HORIZON_YEARS, datetime.max.year), 12, 31)
    matching = [text for text in texts if next(iter(_library_rule(text, _CYCLE_START)), None) is not None]
    return heapq.merge(*(iter(_library_rule(text, first).replace(until=horizon)) for text in matching))


def calendar_walls(rrule: str, start: datetime) -> Iterator[datetime]:
    """Local wall-clock times of an RRULE body after *start*, ascending; ValueError for a refused rule."""
    parts = _split_parts(rrule)
    hours = _times(parts.pop("BYHOUR", None), 23)
    minutes = _times(parts.pop("BYMINUTE", None), 59)
    until = _until(parts.pop("UNTIL", None))
    if len(minutes) > _MAX_MINUTE_VALUES:
        raise ValueError("BYMINUTE")
    _check_shape(parts, len(hours) * len(minutes) == 1)
    for day, _ in groupby(_days(_day_rules(parts), start)):  # two sub-rules may name one day
        for hour in hours:
            for minute in minutes:
                wall = day.replace(hour=hour, minute=minute)
                if wall > until:
                    return
                if wall > start:
                    yield wall
