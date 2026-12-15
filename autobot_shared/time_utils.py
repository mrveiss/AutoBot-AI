# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Shared UTC timestamp helpers.

Canonical format (#5169): **`+00:00` ISO-8601 produced by `utc_timestamp()`.**

The parser audit at `docs/developer/audits/datetime-parsing-audit.md`
established that 86% of internal `fromisoformat` callers (55 of 64
files) are unguarded against `Z`-suffix input — they parse only the
`+00:00` form. Python 3.10's `fromisoformat` raises `ValueError` on
`Z`-suffix input. Aligning new producers with what the codebase
already parses is the safe direction.

Selection rule
--------------

``utc_timestamp()`` — **default. Use for all new code.**
    Returns ``+00:00`` ISO-8601 with microseconds
    (e.g. ``2026-04-18T19:34:50.123456+00:00``).
    Round-trips via ``datetime.fromisoformat`` on Python 3.10+.

Migration plan (#5169 part C)
-----------------------------

1. ✅ Selection rule documented (PR #5176)
2. ✅ Audit + canonicalization decision (this PR)
3. ✅ Migrated 57 direct ``datetime.utcnow().isoformat()`` sites
   to ``utc_timestamp()`` — tracked by #5178
4. ✅ Migrated ``workflow_versioning._utc_now`` → ``utc_timestamp``
   (``services/workflow_versioning.py`` now imports it under that alias)
5. ✅ Deleted ``utc_timestamp_z()`` (after step 4)
6. ✅ Python 3.11+ upgrade — the ``.replace("Z", "+00:00")`` shim sites are
   gone. ``fromisoformat`` has accepted a ``Z`` suffix natively since 3.11
   and the platform runs 3.14 in CI, both Dockerfiles and every Ansible
   role. Closed by #13755; the step stayed marked pending for four minor
   versions after its precondition cleared, which is how the recorded count of
   nine drifted from the three that were actually left.

This plan is complete. A step still marked pending after its blocker has
cleared stops being a plan and becomes noise — if a future step is added here,
retire it when it lands rather than leaving the next reader to re-derive the
state, as #13755 had to.
"""

from datetime import datetime, timezone


def utc_timestamp() -> str:
    """Return current UTC time as ISO-8601 with ``+00:00`` offset.

    Format: ``YYYY-MM-DDTHH:MM:SS.ffffff+00:00`` (microsecond precision).
    Default helper for new code — see module docstring for selection rule.
    """
    return datetime.now(timezone.utc).isoformat()


def now_utc() -> datetime:
    """Return current UTC time as a tz-aware ``datetime``.

    Companion to :func:`utc_timestamp` for callers that need the
    ``datetime`` object itself (e.g. dataclass / Pydantic
    ``default_factory=``, ORM column ``default=``, arithmetic with
    ``timedelta``) rather than the ISO-8601 string.

    Equivalent to ``datetime.now(timezone.utc)`` but importable as a
    module-level callable so dataclass / Pydantic field defaults can
    pass it directly without a lambda::

        timestamp: datetime = field(default_factory=now_utc)
        # vs
        timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    Replaces ``datetime.utcnow`` (which Python 3.12 deprecates and
    which returns a tz-NAIVE datetime that mis-compares against
    tz-aware values) — see #5211 audit at
    ``docs/developer/audits/datetime-utcnow-non-isoformat-audit.md``.
    """
    return datetime.now(timezone.utc)


def to_rfc3339(value: datetime) -> str:
    """Render *value* as RFC3339 with a single ``Z`` suffix.

    Appending ``"Z"`` to ``isoformat()`` is only correct for a NAIVE UTC
    datetime. On an aware one the offset is already present, so the result
    carries a doubled zone -- ``2026-07-29T13:23:29+00:00Z`` -- which strict
    parsers reject. Prometheus answered every such range query with HTTP 400
    (#12967), and because the caller only logged a warning the graphs simply
    came back empty.

    Naive input is treated as UTC, matching :func:`parse_utc_iso`.

    Args:
        value: Aware or naive datetime.

    Returns:
        RFC3339 string ending in exactly one ``Z``.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_utc_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string and return a tz-aware UTC datetime.

    Accepts three forms:
    - ``+00:00`` offset (canonical, produced by :func:`utc_timestamp`)
    - ``Z`` suffix (legacy producers, and external ones such as Notion and git)
    - **Naive** (no offset/suffix) — assumed UTC and tagged as such

    Use this in consumer code that compares parsed timestamps against
    aware ``datetime`` values (e.g. ``cutoff = now_utc() - timedelta(...)``)
    when the input string may originate from external sources or legacy
    producers. Avoids the ``TypeError: can't compare offset-naive and
    offset-aware datetimes`` class flagged in #5350.

    Raises ``ValueError`` on non-string or malformed input — matches the
    ``datetime.fromisoformat`` exception surface adopters expect (#5464).
    Non-string inputs previously escaped as ``AttributeError`` from an inner
    ``.replace()`` call, slipping past the common
    ``except (ValueError, TypeError)`` adopter pattern. The explicit
    ``isinstance`` check is what preserves that surface now that the
    ``.replace()`` is gone (#13755).
    """
    if not isinstance(value, str):
        raise ValueError(f"parse_utc_iso: expected str, got {type(value).__name__}")
    # #13755: no ``Z`` shim — fromisoformat has parsed the suffix natively
    # since 3.11 and the platform floor is 3.14 (enforced at boot, #13738).
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def event_time(stamp: str | None, fallback: datetime) -> datetime:
    """The moment a recorded event happened: its own *stamp*, else *fallback* (an unstamped or unreadable record).

    The result is always UTC (an offset stamp is converted), so the day and hour read from it are UTC's.
    Every counter one event feeds reads the time here, from the record, rather than sampling the clock again, so
    an event recorded across midnight or an hour boundary lands on the same day and hour in all of them (#23086).
    """
    try:
        return parse_utc_iso(stamp).astimezone(timezone.utc) if stamp else fallback
    except ValueError:
        return fallback
