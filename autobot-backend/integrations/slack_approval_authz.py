# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23292: who may decide a Slack thread approval, via the remote-approval authorisation.

The channel half of ``reply_is_authorised`` holds by construction: replies are read from the
channel stored with the thread, so the channel passed in is always the delivery's own.
"""

from typing import Any, Dict, List

from services.approval_reply_parser import explicit_thread_verdict
from services.remote_approval import DeliveredApproval, reply_is_authorised


def clean_senders(raw: Any) -> tuple[str, ...]:
    """Allowed approver ids from request params; anything but a list of strings admits nobody."""
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(sid for sid in raw if isinstance(sid, str) and sid)


def first_authorised_verdict(approval_id: str, thread_info: Dict[str, Any], replies: List[Dict[str, Any]]):
    """(decision, user id) of the first explicit verdict from an allowed sender, else None.

    Authorisation is the remote-approval one (#14068): the sender id is Slack's authenticated
    ``user`` field, never the text, and an empty allowlist admits nobody (#23292).
    """
    delivery = DeliveredApproval(
        approval_id=approval_id,
        platform="slack",
        channel_id=thread_info["channel"],
        allowed_senders=clean_senders(thread_info.get("allowed_senders")),
    )
    for msg in replies:
        label = explicit_thread_verdict(msg.get("text") or "")
        user = msg.get("user")
        if label is None or not isinstance(user, str):
            continue
        if reply_is_authorised(delivery, "slack", delivery.channel_id, user):
            return label, user
    return None
