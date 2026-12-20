# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a registered remote approval target is still backed by what it was registered from (#23307).

A target names who may answer an approval. For a Slack target that name is only as good as the stored Slack user
token it was verified from, so each use re-checks three things: the target is bound to a secret at all, that secret
is still the owner's and unrotated, and Slack still says the token belongs to the registered sender.

The answer has four values on purpose. ``ABSENT`` is "nothing registered" (the caller applies its default). ``HOLDS``
is a target that is still backed. ``DROP`` is a definite "no longer backed": ``RemoteApprovalRouting`` replaces the
target with a revoked tombstone (``_REVOKE_IF_UNCHANGED_LUA``), never deletes it, so the loss cannot read as ``ABSENT``
and widen who may answer. ``UNKNOWN`` is "could not be told" (store, network or Slack trouble): the caller refuses for
this call and keeps the target, because a blip must not undo a registration.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING

from autobot_shared.logging_manager import get_logger

if TYPE_CHECKING:
    from services.remote_approval_routing import RemoteTarget

logger = get_logger(__name__)

_SLACK = "slack"


class TargetVerdict(str, Enum):
    #: No target is registered at all: the caller applies its default.
    ABSENT = "absent"
    #: Registered and still backed by the secret, version and Slack identity it was verified from.
    HOLDS = "holds"
    #: Definitely no longer backed. The routing store leaves a revoked tombstone, not an empty key.
    DROP = "drop"
    #: Could not be told (store, network or Slack trouble): refused for this call, kept as registered.
    UNKNOWN = "unknown"


async def _slack_sender_holds(target: "RemoteTarget") -> bool:
    from services.slack_identity import confirm_slack_identity

    identity = await confirm_slack_identity(target.bound_owner_id, target.bound_secret_id)
    return (
        identity is not None
        and target.allowed_senders == (identity.user_id,)
        and identity.secret_version == target.bound_version
    )


async def target_verdict(target: "RemoteTarget") -> TargetVerdict:
    """Whether *target* still holds. An unbound target that names senders never does: nothing verified them."""
    if not target.bound_secret_id:
        return TargetVerdict.DROP if target.allowed_senders else TargetVerdict.HOLDS
    try:
        from services.secret_binding import binding_holds

        if not await binding_holds(target.bound_owner_id, target.bound_secret_id, target.bound_version):
            return TargetVerdict.DROP
        if target.platform != _SLACK:
            return TargetVerdict.HOLDS
        return TargetVerdict.HOLDS if await _slack_sender_holds(target) else TargetVerdict.DROP
    except Exception as exc:  # noqa: BLE001 - "could not be told" is not "no longer backed"
        logger.warning("Could not re-verify a remote approval target: %s", type(exc).__name__)
        return TargetVerdict.UNKNOWN
