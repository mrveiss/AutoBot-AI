# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How long one reconciler remediation duty may hold up the others (#14383, #14515).

The reconciler runs its duties one after the other and restarts nodes and services one at a time:
the playbook executor works on one shared code tree, so two restarts must not overlap (#14570).
Each restart can take minutes. Without a bound, a pass over many dead nodes delays the health,
rollback and role checks of the whole fleet by the sum of their waits.

So each duty stops STARTING restarts once ``REMEDIATION_PASS_BUDGET_S`` is spent, and the rest wait
for the next pass. A restart already running is finished. The longest a duty can take is therefore
the budget plus one restart:

* nodes: budget + ``AUTOBOT_REMEDIATION_PLAYBOOK_TIMEOUT_S`` + ``AUTOBOT_REMEDIATION_HEARTBEAT_WAIT_S``
* services: budget + ``AUTOBOT_SERVICE_RESTART_PLAYBOOK_TIMEOUT_S``

plus the code sync before that one playbook, whose git commands have their own timeouts, or a few seconds
of waiting when another run has the checkout (``TIMED_RUN_WAIT_S`` in ``code_tree_lock``). The two
duties run back to back, so the other checks can wait for the sum: 390 s + 300 s at the defaults. The
number of nodes or services does not appear in it.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from time import monotonic

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from services.service_remediation_tracker import read_service_remediation

logger = get_logger(__name__)

# min_v=1: with 0 no restart would ever start.
REMEDIATION_PASS_BUDGET_S = env_int_clamped("AUTOBOT_REMEDIATION_PASS_BUDGET_S", 120, min_v=1)


async def run_within_budget(what: str, items: Iterable, attempt: Callable[..., Awaitable]) -> None:
    """``await attempt(item)`` for each item, in order, until the budget is spent."""
    items = list(items)
    started = monotonic()
    for done, item in enumerate(items):
        if monotonic() - started >= REMEDIATION_PASS_BUDGET_S:
            logger.info(
                "Remediation budget of %ds spent: %d of %d %s wait for the next pass",
                REMEDIATION_PASS_BUDGET_S,
                len(items) - done,
                len(items),
                what,
            )
            return
        await attempt(item)


def _attempt_order(last_attempt: datetime | None) -> tuple:
    return (last_attempt is not None, last_attempt or 0)


def nodes_by_last_attempt(nodes: Iterable, trackers: dict) -> list:
    """Never attempted first, then the longest ago, so a node that had to wait gets its turn."""
    return sorted(nodes, key=lambda node: _attempt_order(trackers.get(node.node_id, {}).get("last_attempt")))


def services_by_last_attempt(services: Iterable) -> list:
    """The same order for service rows, whose tracker is stored on the row."""

    def key(service) -> tuple:
        try:
            return _attempt_order(read_service_remediation(service)["last_attempt"])
        except (AttributeError, TypeError, ValueError):
            return _attempt_order(None)  # an unreadable row must not stop the sweep; its own attempt reports it

    return sorted(services, key=key)


class NodeSelection:
    """Which nodes the last few passes selected for a restart.

    A node selected now and in one of the passes before has been waiting for its turn, however long
    that took. Its attempt count must not expire meanwhile, or a large outage could never reach the
    attempt limit (#14515). A few passes, not one: a node that misses a single ping is OFFLINE, and
    so not selected, for one pass. A pass that fails before it selects changes nothing here.
    """

    _PASSES = 5

    def __init__(self) -> None:
        self._passes: deque[frozenset] = deque(maxlen=self._PASSES)

    def select(self, node_ids: Iterable[str]) -> None:
        self._passes.append(frozenset(node_ids))

    def clear(self) -> None:
        """Remediation is switched off, so nothing is waiting for it."""
        self._passes.clear()

    def was_waiting(self, node_id: str) -> bool:
        selected = [node_id in ids for ids in self._passes]
        return any(selected[:-1]) and selected[-1]


async def run_duties(duties: Iterable[Callable[[], Awaitable]]) -> None:
    """Run each duty; one that fails is logged and does not cost the others their turn."""
    for duty in duties:
        try:
            await duty()
        except Exception:
            logger.exception("Reconciler duty %s failed", getattr(duty, "__name__", duty))
