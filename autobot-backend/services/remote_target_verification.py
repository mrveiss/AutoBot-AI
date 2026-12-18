# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a registered remote approval target is still backed by what it was registered from (#23307).

A target names who may answer an approval. For a Slack target that name is only as good as the stored Slack user
token it was verified from, so each use re-checks three things: the target is bound to a secret at all, that secret
is still the owner's and unrotated, and Slack still says the token belongs to the registered sender.

The answer has three values on purpose. ``DROP`` is a definite "no longer backed": the caller may delete the
target. ``UNKNOWN`` is "could not be told" (store, network or Slack trouble): the caller refuses for this call and
keeps the target, because a blip must not undo a registration.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger

if TYPE_CHECKING:
    from services.remote_approval_routing import RemoteTarget

logger = get_logger(__name__)

_SLACK = "slack"


class Verdict(str, Enum):
    #: No target is registered at all: the caller applies its default.
    ABSENT = "absent"
    HOLDS = "holds"
    DROP = "drop"
    UNKNOWN = "unknown"


async def _slack_sender_holds(target: "RemoteTarget") -> bool:
    from services.slack_identity import confirm_slack_identity

    identity = await confirm_slack_identity(target.bound_owner_id, target.bound_secret_id)
    return identity is not None and target.allowed_senders == (identity.user_id,)


async def target_verdict(target: "RemoteTarget") -> Verdict:
    """Whether *target* still holds. An unbound target that names senders never does: nothing verified them."""
    if not target.bound_secret_id:
        return Verdict.DROP if target.allowed_senders else Verdict.HOLDS
    try:
        from services.secret_binding import binding_holds

        if not await binding_holds(target.bound_owner_id, target.bound_secret_id, target.bound_version):
            return Verdict.DROP
        if target.platform != _SLACK:
            return Verdict.HOLDS
        return Verdict.HOLDS if await _slack_sender_holds(target) else Verdict.DROP
    except Exception as exc:  # noqa: BLE001 - "could not be told" is not "no longer backed"
        logger.warning("Could not re-verify a remote approval target: %s", type(exc).__name__)
        return Verdict.UNKNOWN
