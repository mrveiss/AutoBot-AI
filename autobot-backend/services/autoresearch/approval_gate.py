# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A significant experiment improvement waits for an administrator (#2599, #13421).

The request is a row of the ``approvals`` table with source ``autoresearch``, so the approvals
inbox shows it and any process can take the decision. The run that asked reads its own row
(:func:`services.approval_wait.wait_for_decision`).
"""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from typing import Any, Awaitable, Dict

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.risk_tier import RiskTier
from autobot_shared.ssot_constants import TimingConstants
from autobot_shared.time_utils import now_utc
from models.approval import Approval, ApprovalSource, ApprovalStatus, ApprovalType
from services.approval_gate_service import ApprovalGateService
from services.approval_wait import wait_for_decision
from user_management.database import get_async_session_factory

from .config import AutoResearchConfig
from .models import Experiment, ExperimentState
from .store import ExperimentStore

logger = get_logger(__name__)

APPROVAL_WAIT_SECONDS: float = env_float_clamped(
    "AUTOBOT_AUTORESEARCH_APPROVAL_WAIT_SECONDS", 60.0, min_v=1.0, positive_finite=True
)
SOURCE = ApprovalSource.AUTORESEARCH.value
#: Generic on purpose: the title travels on the ``global`` event, which reaches every client.
TITLE = "Autoresearch experiment waiting for approval"
#: The most a cancelled run spends on discarding its held experiment.
_CANCEL_SETTLE_SECONDS: float = TimingConstants.MEDIUM_DELAY


async def settle_held_experiment(store: ExperimentStore, experiment: Experiment, metrics: Any, approved: bool) -> None:
    """Give a held (``completed``) experiment its answer: only a yes keeps it and moves the baseline.

    A baseline that became better during the wait stays.
    """
    if experiment.state != ExperimentState.COMPLETED:
        return
    if approved:
        experiment.state = ExperimentState.KEPT
        baseline = await store.get_baseline()
        if baseline is None or experiment.result.val_bpb < baseline:
            await store.set_baseline(experiment.result.val_bpb)
    else:
        experiment.state = ExperimentState.DISCARDED
    metrics.state = experiment.state.value
    await store.save_experiment(experiment, old_state=ExperimentState.COMPLETED)


async def settle_if_cancelled(
    handling: Awaitable[None], store: ExperimentStore, experiment: Experiment, metrics: Any
) -> None:
    """Await *handling*; a cancel discards the experiment still held, then goes on."""
    try:
        await handling
    except asyncio.CancelledError:
        try:
            settling = settle_held_experiment(store, experiment, metrics, approved=False)
            await asyncio.shield(asyncio.wait_for(settling, timeout=_CANCEL_SETTLE_SECONDS))
        except Exception:
            logger.warning("Could not discard cancelled experiment %s", experiment.id, exc_info=True)
        raise


class ApprovalGate:
    """Files the approval behind a significant improvement and waits for its answer."""

    def __init__(self, config: AutoResearchConfig | None = None) -> None:
        self.config = config or AutoResearchConfig()

    def check_approval_needed(self, improvement_pct: float | None, threshold: float) -> bool:
        """Return True when improvement_pct meets or exceeds threshold.

        Args:
            improvement_pct: Percentage improvement over baseline (positive = better).
            threshold: Minimum percentage to require approval.

        Returns:
            True if human approval is required before accepting the improvement.
        """
        if improvement_pct is None:
            return False
        return improvement_pct >= threshold

    async def request_approval(
        self,
        session_id: str,
        experiment_id: str,
        details: Dict[str, Any],
        *,
        wait_seconds: float = APPROVAL_WAIT_SECONDS,
        owner_user: str | None = None,
    ) -> Approval:
        """File the pending row; it expires after *wait_seconds*. Raises when it cannot be written."""
        async with get_async_session_factory()() as db:
            approval = await ApprovalGateService(db).create_approval(
                title=TITLE,
                approval_type=ApprovalType.WORKFLOW_GATE.value,
                requested_by_agent=f"autoresearch:{session_id}",
                description=f"Experiment {experiment_id}",
                context={
                    "session_id": session_id,
                    "experiment_id": experiment_id,
                    "details": details,
                    "requested_at": time.time(),  # ``created_at`` is a column without a time zone
                },
                source=SOURCE,
                risk_tier=RiskTier.MEDIUM.value,
                expires_at=now_utc() + timedelta(seconds=wait_seconds),
                owner_user=owner_user,
            )
        logger.info("ApprovalGate: approval %s filed for experiment %s", approval.id, experiment_id)
        return approval

    async def wait_for_approval(self, approval: Approval, poll_interval: float = 5.0) -> str:
        """Wait on *approval* until it expires.

        Returns 'approved', 'rejected', 'timeout', or another non-pending status; only 'approved'
        means yes.
        """
        status = await wait_for_decision(approval.id, approval.expires_at, poll_interval)
        if status in (ApprovalStatus.EXPIRED.value, ApprovalStatus.PENDING.value):
            status = "timeout"
        logger.info("ApprovalGate: approval %s ended as %s", approval.id, status)
        return status
