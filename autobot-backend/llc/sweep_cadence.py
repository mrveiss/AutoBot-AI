# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""When the stalled-run sweep runs: one definition for the beat schedule and for a run lease's deadline (#23221).

``celery_app`` schedules the sweep as ``crontab(minute=STALLED_SWEEP_MINUTE)``, i.e. once an hour, and
``llc.scheduler.run_workspace`` adds ``STALLED_SWEEP_INTERVAL_SECONDS`` to a run lease so the lease outlives the
sweep that closes out a stalled run. Changing the schedule's shape (not just the minute) means changing the interval.
"""

#: The minute of each hour the sweep runs at.
STALLED_SWEEP_MINUTE = 20
#: The time between two sweeps: ``crontab(minute=N)`` fires hourly.
STALLED_SWEEP_INTERVAL_SECONDS = 60 * 60
