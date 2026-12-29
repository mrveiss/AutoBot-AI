# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a job that says it is running still is: the one rule for every job store (#14863).

A job's status is only ever advanced by its own work. One whose work died stays "running" and blocks every later
attempt, so a store lets a new job take over from one that shows no sign of life. Every store judges that the same
way, on **progress and never on age**: a legitimate fleet operation can outlast any fixed bound, and ending one that
still works is worse than the block it cures.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone

from autobot_shared.time_utils import parse_utc_iso

#: The longest silence between two signs of life. Generous on purpose: it bounds the gap, not the duration of a job.
JOB_SILENCE_LIMIT_SECONDS = 1800
#: How long a job waits for work that it handed to another process. Twice the silence limit, so the waiting job must
#: report progress itself while it waits, or it would be judged dead half way (#14685).
JOB_HANDED_OVER_WAIT_SECONDS = 2 * JOB_SILENCE_LIMIT_SECONDS


def _epoch_seconds(sign: float | str | datetime | None) -> float | None:
    """*sign* as seconds since the epoch, or None when it is absent or cannot be read. A naive time is UTC."""
    if not sign:
        return None
    try:
        moment = parse_utc_iso(sign) if isinstance(sign, str) else sign
        if isinstance(moment, datetime):
            return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).timestamp()
        seconds = float(moment)
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) else None


def shows_no_sign_of_life(last_sign: float | str | datetime | None, silence_limit: float) -> bool:
    """True when the *last_sign* of progress is longer ago than *silence_limit* seconds.

    Pass the last progress stamp, or the start time for a job that never stamped one. An absent or unreadable stamp
    is False: a job that may be running is never ended on a bad reading.
    """
    seen = _epoch_seconds(last_sign)
    return seen is not None and time.time() - seen > silence_limit
