# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One save of the Telegram bot's settings at a time, and what the administrator reads when one fails (#24141).

A save tells Telegram the new webhook secret and then stores the settings. Of two saves at the same moment,
Telegram could keep the secret of the one and the store that of the other.
"""

from typing import Awaitable, Callable, TypeVar

from fastapi import HTTPException, status

from autobot_shared.error_boundaries.types import PassThroughError
from autobot_shared.leader_lease import LeaderLease, LeaderLeaseLost, worker_identity
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure

logger = get_logger(__name__)

SAVE_LEASE_KEY = "autobot:telegram:saving"
T = TypeVar("T")

# Each says what is stored now (#24100).
REFUSED = "Telegram refused the change. Nothing was saved, the settings from before still apply."
NO_ANSWER = (
    "Telegram did not confirm the change, so nothing was saved. It may have made the change anyway: "
    "save again, or messages may not arrive."
)
NOT_ENCRYPTED = "The new settings could not be encrypted. Nothing was changed, the settings from before still apply."
NOT_STORED = (
    "The store did not confirm the new settings, so it is not known whether they were saved. "
    "Telegram may use them already: save again, or messages may not arrive."
)
SAVING = (
    "Another save of these settings is running, or ended without an answer a moment ago. "
    "Your change was not made: reload the page and look first."
)
NO_STORE = "The store of the settings does not answer, so nothing was changed. Try again later."
CUT_OFF = "The save was cut off, so it is not known what applies now: save again, or messages may not arrive."


def not_configured(exc: Exception, detail: str) -> HTTPException:
    """The 500 for a failure on our side; raises *exc* itself when the web layer has an answer for it."""
    logger.error("Failed to configure Telegram bot: %s", describe_failure(exc))
    if isinstance(exc, PassThroughError):
        raise exc
    return HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=detail)


async def save_alone(save: Callable[[], Awaitable[T]]) -> T:
    """The answer of *save*, which runs while no other save does, in any worker; 409 for one that comes meanwhile."""
    lease = LeaderLease(SAVE_LEASE_KEY, worker_id=worker_identity(unique=True), label="Saving the Telegram settings")
    try:
        held = await lease.hold_or_refresh()
    except Exception as exc:
        logger.error("The lease for saving the Telegram settings failed: %s", describe_failure(exc))
        held = None
    if held is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NO_STORE)
    if not held:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=SAVING)
    try:
        return await lease.run_while_held(save)
    except LeaderLeaseLost as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=CUT_OFF) from exc
