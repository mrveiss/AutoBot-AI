# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""When a heartbeat run counts as stalled: the deadline and the age it is measured from.

Shared by the stalled-run sweep (which closes such runs out) and ``run_status`` (whose
busy check ignores them), so both read one definition (#19582 review, #19642). Kept
apart from the sweep because the sweep module registers a Celery task and pulls in
``celery`` and ``workspace_lease`` at import; ``run_status`` must not pay for that. It
lives in ``llc.services``, not ``llc.scheduler``: the scheduler package imports its task
modules eagerly (GH#12318), so a leaf placed there would load with every package import.
The sweep depends on this leaf and on ``run_status``'s callers, never the reverse.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func

from autobot_shared.env_utils import env_int
from llc.models.enums import LLCRunStatus
from llc.models.heartbeat_run import LLCHeartbeatRun

# The default when LLC_RUN_STALL_TIMEOUT_SECONDS is unset. Six hours is longer than
# any adapter run observed to date and short enough that an abandoned run is noticed
# the same working day. Lower it and long legitimate runs get killed; raise it and
# the failure it exists to catch stays invisible for longer.
DEFAULT_STALL_TIMEOUT_SECONDS = 6 * 60 * 60


def stall_timeout_seconds() -> int:
    """The stall deadline in seconds, env-var-backed and read at call time.

    Read per call rather than frozen at import, so a changed setting needs no module
    reload to take effect -- tests included (#22946: no in-process reloads).
    """
    return env_int("LLC_RUN_STALL_TIMEOUT_SECONDS", DEFAULT_STALL_TIMEOUT_SECONDS)


def stall_cutoff(now: datetime | None = None) -> datetime:
    """The instant before which a non-terminal run counts as stalled.

    ``run_status`` asks the same question as the sweep (#19582 review): a run the
    sweep would close out no longer counts as the agent being busy.
    """
    return (now or datetime.now(timezone.utc)) - timedelta(seconds=stall_timeout_seconds())


def run_age_anchor(entity=LLCHeartbeatRun):  # noqa: ANN001,ANN201 - an ORM entity or alias
    """How old a run is: ``started_at``, else ``created_at``; one that is ``queued`` counts from its last change.

    A rate-limited run that is queued again keeps the ``started_at`` of its first attempt, so that time does not say how
    long it has been waiting (#24484). One definition for the sweep and ``run_status``'s busy check (#19582 review).
    """
    waiting_since = (entity.status == LLCRunStatus.QUEUED.value, entity.updated_at)
    return case(waiting_since, else_=func.coalesce(entity.started_at, entity.created_at))


__all__ = ["DEFAULT_STALL_TIMEOUT_SECONDS", "run_age_anchor", "stall_cutoff", "stall_timeout_seconds"]
