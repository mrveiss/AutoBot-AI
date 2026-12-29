# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one rule for judging a job dead (#14863)."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest

from autobot_shared.job_liveness import (
    JOB_HANDED_OVER_WAIT_SECONDS,
    JOB_SILENCE_LIMIT_SECONDS,
    shows_no_sign_of_life,
)

_LIMIT = 100


def _forms(seconds_ago: float) -> list:
    """The same moment in each form a job store keeps."""
    moment = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return [time.time() - seconds_ago, moment, moment.replace(tzinfo=None), moment.isoformat()]


@pytest.mark.parametrize("form", range(4), ids=["epoch", "aware", "naive", "text"])
def test_silence_beyond_the_limit_is_dead_in_every_form(form) -> None:
    assert shows_no_sign_of_life(_forms(_LIMIT + 60)[form], _LIMIT)
    assert not shows_no_sign_of_life(_forms(_LIMIT - 60)[form], _LIMIT)


@pytest.mark.parametrize("unreadable", [None, "", 0, "not-a-time", float("nan"), object()])
def test_a_bad_reading_never_ends_a_job(unreadable) -> None:
    assert not shows_no_sign_of_life(unreadable, _LIMIT)


def test_the_wait_for_handed_over_work_stays_twice_the_silence_limit() -> None:
    assert JOB_HANDED_OVER_WAIT_SECONDS == 2 * JOB_SILENCE_LIMIT_SECONDS
