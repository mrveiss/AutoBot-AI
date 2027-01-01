# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place to mint the id of a stored row (#15941)."""

import uuid


def time_ordered_id() -> uuid.UUID:
    """A new UUIDv7: it sorts by creation time and fits the same column as a v4 id.

    Ids made in one process only grow, also within one millisecond. Between
    processes and hosts the order is only as good as their clocks.

    Not for secrets: the id shows when it was made and has fewer random bits than
    ``uuid4``. Tokens, keys and links that grant access use :mod:`secrets`.
    """
    return uuid.uuid7()  # type: ignore[attr-defined]  # in the 3.14 library, not yet in the pinned mypy stubs
