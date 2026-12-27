# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which trees one role's code sync sends to a node (#16562).

A role whose new code needs the matching ``autobot_shared`` gets the library first, beside its own directory, so
a single-role sync cannot ship one without the other.
"""

from __future__ import annotations

import copy
from pathlib import PurePosixPath
from typing import Any

#: The browser worker runs its egress proxy, and with it the address rules, from ``autobot_shared``.
ROLES_SENT_SHARED_FIRST = frozenset({"browser-service"})
_SHARED = "autobot_shared"


def sync_sources(role_name: str, ctx: Any) -> list[tuple[str, Any]]:
    """``(source path, context)`` pairs in the order they are sent; the context carries the target directory."""
    sources = [(path, ctx) for path in ctx.source_paths]
    if role_name in ROLES_SENT_SHARED_FIRST:
        shared = copy.copy(ctx)
        shared.target_path = str(PurePosixPath(ctx.target_path).parent / _SHARED)
        sources.insert(0, (f"{_SHARED}/", shared))
    return sources
