# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The stalled-run sweep's schedule fires hourly, so its interval constant is 3600 seconds (#23221)."""

from celery.schedules import crontab

from llc.sweep_cadence import STALLED_SWEEP_INTERVAL_SECONDS, STALLED_SWEEP_MINUTE


def test_the_sweep_schedule_fires_once_every_hour_so_the_interval_is_an_hour():
    schedule = crontab(minute=STALLED_SWEEP_MINUTE)

    assert schedule.minute == {STALLED_SWEEP_MINUTE}, "one minute of the hour"
    assert schedule.hour == set(range(24)), "every hour"
    assert schedule.day_of_week == set(range(7)) and schedule.day_of_month == set(range(1, 32))
    assert STALLED_SWEEP_INTERVAL_SECONDS == 60 * 60
