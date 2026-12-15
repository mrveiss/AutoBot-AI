# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The user an agent request runs for (#16665).

Read from the producer-only ``request.user_id`` field (#16968): a trusted local producer sets it and
it never crosses the wire, so a deserialized request carries none. Never ``request.metadata`` or
``request.payload``, which a caller or an LLM tool call controls. None means no user, and every
KB read then returns nothing.
"""

from typing import Any


def request_user_id(request: Any) -> str | None:
    """The producer-stamped user of an agent *request*, or None."""
    user_id = getattr(request, "user_id", None)
    return user_id if isinstance(user_id, str) and user_id else None
