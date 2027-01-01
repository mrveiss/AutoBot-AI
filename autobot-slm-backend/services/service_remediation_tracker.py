# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A (node, service)'s remediation tracker, persisted on the row itself (#16712).

Was `ReconcilerService._service_remediation_tracker`, process memory every
SLM backend restart silently reset -- and every update-all deploy restarts
the backend in its first play, so a permanently-failing service got three
fresh attempts after every single deploy, forever. `Service.extra_data` is
already read and written every heartbeat, so the tracker rides along with it
instead of a second, unreliable store.
"""

from __future__ import annotations

from datetime import datetime, timezone

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import parse_utc_iso
from models.database import Service
from service_status import SystemdState
from services.code_tree_lock import TREE_BUSY_EXIT

logger = get_logger(__name__)

_ZERO_TRACKER = {"count": 0, "last_attempt": None, "exhausted": False, "last_cause": None}

# #20796: a restart counts as recovery only once the unit has stayed up this long after it.
# Before #20767 systemd's start limit parked a crash-looping unit; reset-failed now clears that
# park, so without a settle period a unit that starts and crashes again restarts forever and
# never reaches exhaustion. It is CONTINUOUS uptime (``healthy_since``), so the floor is two
# heartbeats: one healthy beat alone must never be enough.
SERVICE_RESTART_SETTLE_S = env_int_clamped("AUTOBOT_SERVICE_RESTART_SETTLE_S", 600, min_v=60, max_v=86400)
_UP_STATES = frozenset({SystemdState.RUNNING.value, SystemdState.COMPLETED.value})
#: The cause of a restart that never started, because another run kept the code checkout (#14570) or a copy was
#: writing the service's directory (#23746).
NOT_STARTED = "the restart did not start: the code was in use by another run"
CRASHED_AFTER_START = "the restart succeeded, but the unit failed again within {settle}s of starting"


def read_service_remediation(service: Service) -> dict:
    """The tracker, read from the row. Absent means never attempted.

    A malformed stored value (#17096 review: anything not a dict -- a stray
    string or list some other writer left behind) resets to never-attempted
    and is logged, rather than raising ``AttributeError`` out of ``.get()``
    into the caller. One bad row must not be indistinguishable from a crash.

    ``last_cause`` (#17096 review, #16712 AC: exhaustion must name "the node,
    the service AND the captured cause") is the last restart attempt's own
    failure reason -- ``None`` when the last attempt succeeded, or when there
    has not been one yet.
    """
    raw = (service.extra_data or {}).get("remediation") or {}
    if not isinstance(raw, dict):
        logger.warning(
            "service_remediation_tracker: %s has a malformed remediation value (%r), resetting to zero",
            getattr(service, "service_name", "<unknown>"),
            raw,
        )
        return dict(_ZERO_TRACKER)
    last_attempt_raw = raw.get("last_attempt")
    return {
        "count": raw.get("count", 0),
        "last_attempt": parse_utc_iso(last_attempt_raw) if last_attempt_raw else None,
        "exhausted": bool(raw.get("exhausted", False)),
        "last_cause": raw.get("last_cause"),
    }


def write_service_remediation(service: Service, tracker: dict) -> None:
    """Persist *tracker* onto the row.

    A genuine COPY of ``extra_data``, not the same dict mutated in place and
    handed back -- SQLAlchemy's JSON column does not reliably flag that as
    dirty (same gotcha as ``reconciler.py``'s ``_update_existing_service``).
    """
    last_attempt = tracker.get("last_attempt")
    existing_extra = dict(service.extra_data or {})
    existing_extra["remediation"] = {
        "count": tracker["count"],
        "last_attempt": last_attempt.isoformat() if last_attempt else None,
        "exhausted": bool(tracker.get("exhausted", False)),
        "last_cause": tracker.get("last_cause"),
    }
    service.extra_data = existing_extra


def clear_service_remediation(service: Service) -> bool:
    """Drop the row's tracker entirely. Returns False (a no-op) when there was none."""
    if not (service.extra_data or {}).get("remediation"):
        return False
    existing_extra = dict(service.extra_data or {})
    existing_extra.pop("remediation", None)
    service.extra_data = existing_extra
    return True


def attempts_after_failure(count: int, cause: str | None) -> int:
    """The attempt count after a failed restart. One that never started says nothing about the unit (#14570)."""
    return count if cause == NOT_STARTED else count + 1


def which_attempt(count: int, cause: str | None, limit: int) -> str:
    """How to name the attempt that just failed after *count* earlier ones: only one that counts has a number."""
    return f"not counted: {cause}" if cause == NOT_STARTED else f"attempt {count + 1}/{limit}"


def tracker_after_restart(previous: dict, success: bool, cause: str | None) -> dict:
    """The tracker after one restart attempt (#20796), stamped when the attempt RETURNED: the
    playbook can run for minutes, and the cooldown counts from its end.

    A successful start still counts: the count is cleared only once the unit settles (see
    ``settle_remediation``). Its cause is what exhaustion reports if the unit fails again
    before settling; a settled unit's tracker is dropped, so that text is never read otherwise.
    """
    return {
        "count": previous["count"] + 1 if success else attempts_after_failure(previous["count"], cause),
        "last_attempt": datetime.now(timezone.utc),
        "exhausted": False,
        "last_cause": CRASHED_AFTER_START.format(settle=SERVICE_RESTART_SETTLE_S) if success else cause,
    }


def settle_remediation(extra_data: dict, status: str, now) -> None:
    """Advance a row's tracker on one heartbeat: drop it only after continuous uptime (#20796).

    ``healthy_since`` is set on the first ``running``/``completed`` beat and cleared on any other
    status (``crash-loop``, ``starting``, ``failed`` ...), so a flapping unit never settles and an
    exhausted tracker survives a single late healthy beat. A new restart attempt writes a fresh
    tracker without it (``write_service_remediation``), so uptime is counted from that start.
    """
    raw = extra_data.get("remediation")
    if not isinstance(raw, dict) or not raw:
        extra_data.pop("remediation", None)  # a malformed value: nothing to keep (#17096)
        return
    if status not in _UP_STATES:
        extra_data["remediation"] = {**raw, "healthy_since": None}
        return
    since = _healthy_since(raw)
    if since is None:
        extra_data["remediation"] = {**raw, "healthy_since": now.isoformat()}
    elif (now - since).total_seconds() >= SERVICE_RESTART_SETTLE_S:
        extra_data.pop("remediation", None)


def _healthy_since(raw: dict):
    """The stored start of continuous uptime, or None when absent or unreadable (a heartbeat must not raise)."""
    value = raw.get("healthy_since")
    try:
        return parse_utc_iso(value) if value else None
    except (TypeError, ValueError):
        logger.warning("service_remediation_tracker: unreadable healthy_since %r, restarting the uptime count", value)
        return None


def log_restart_result(service_name: str, hostname: str, timeout_s: int, result: dict) -> tuple[bool, str | None]:
    """Log and interpret one execute_playbook result. Helper for
    ``reconciler.py``'s ``_restart_service_via_ansible`` -- extracted here (not
    the ratchet-grandfathered ``reconciler.py``) purely for line-count room.

    A timeout must read as a failure, never a silent success (#14524) --
    ``result["success"]`` already reflects that (execute_playbook's
    ``returncode == 0`` check), this only chooses which message to log.
    ``result.get("output", ...)``, not ``.get("error", ...)``: execute_playbook
    never returns an "error" key, only "output".

    Returns ``(success, cause)``, ``cause`` ``None`` on success -- the last
    attempt's own failure reason otherwise (#16712 AC: an exhaustion event
    must name it, not only the node and service).
    """
    if result.get("success"):
        logger.info("Successfully restarted %s on %s", service_name, hostname)
        return True, None
    if result.get("returncode") == TREE_BUSY_EXIT:
        logger.warning("%s on %s was not restarted: %s", service_name, hostname, result.get("output"))
        return False, NOT_STARTED
    if result.get("timed_out"):
        cause = str(result.get("output") or f"timed out after {timeout_s}s")
        logger.warning("Restart of %s on %s timed out after %ds -- killed (#14524)", service_name, hostname, timeout_s)
        return False, cause
    cause = str(result.get("output", "Unknown error"))
    logger.warning("Failed to restart %s on %s: %s", service_name, hostname, cause)
    return False, cause
