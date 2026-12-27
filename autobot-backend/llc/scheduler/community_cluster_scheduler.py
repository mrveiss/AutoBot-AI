# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""LLC community-clustering scheduler (#4834, #13210).

Runs every 6 hours. Builds a NetworkX graph from MeshDB edges, runs community
detection, and promotes the highest-degree node in each community to an
anchor node so NeuralMeshRetriever's anchor seeding stays fresh.

Previously hand-rolled as a bare ``while True`` loop inside
``initialization/lifespan.py`` (GH#4834). That copy diverged from the
cancellation-safety contract ``PollLoopScheduler`` already provides to every
other LLC scheduler (LivenessMonitor, BudgetWatchdog, SessionCheckpointer):
its ``honour_pending_cancellation()`` call lived only in the ``except`` arm
(the exact defect #13203 fixed for the other three) and its shutdown drain
was an unbounded, unshielded ``asyncio.gather(task)`` (the exact defect
#13203's ``aclose()`` bound). Subclassing ``PollLoopScheduler`` instead of
copy-pasting a second implementation of both fixes is deliberate — one
correct, tested implementation of the pattern.
"""

import asyncio
from typing import Any

from autobot_shared.env_utils import env_float
from autobot_shared.logging_manager import get_logger
from autobot_shared.poll_loop_scheduler import PollLoopScheduler

logger = get_logger(__name__)

# Env-var-backed rather than literals (#13085): these two numbers are the whole
# cost of an abandoned clustering loop — a 300 s initial delay followed by a 6 h
# re-armed interval is what kept a test worker's event loop alive long after the
# work was done. A deployment (or a test that deliberately opts the schedulers
# back in) must be able to shorten them without editing code.
_CLUSTER_INTERVAL_SECONDS = env_float("LLC_COMMUNITY_CLUSTER_INTERVAL_SECONDS", 6 * 3600)
_INITIAL_DELAY_SECONDS = env_float("LLC_COMMUNITY_CLUSTER_INITIAL_DELAY_SECONDS", 300)

# Indirection so a test can patch just this module's initial-delay sleep
# (``patch("llc.scheduler.community_cluster_scheduler._sleep", ...)``)
# without reaching through to ``asyncio.sleep`` on the shared ``asyncio``
# module object, which would affect every other coroutine in the process for
# the duration of the patch.
_sleep = asyncio.sleep


class CommunityClusteringScheduler(PollLoopScheduler):
    """Periodic community-clustering pass over the mesh graph."""

    _task_name = "llc-community-clusterer"

    def __init__(self, mesh_db: Any, poll_interval: float = _CLUSTER_INTERVAL_SECONDS) -> None:
        super().__init__(poll_interval)
        self._mesh_db = mesh_db
        self._first_tick = True

    def start(self) -> None:
        """Start the background polling loop."""
        if super().start():
            logger.info(
                "CommunityClusterer: periodic loop started (interval=%dh)",
                int(self._poll_interval // 3600),
            )

    async def _tick(self) -> None:
        if self._first_tick:
            self._first_tick = False
            # A bare sleep, not driver code — a cancellation delivered here
            # propagates as a real CancelledError, no masking possible.
            await _sleep(_INITIAL_DELAY_SECONDS)

        from services.mesh_brain.community_clusterer import CommunityClusterer

        promoted = await CommunityClusterer(self._mesh_db).run()
        logger.info("CommunityClusterer periodic run: %d anchors promoted", len(promoted))
