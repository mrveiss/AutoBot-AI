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


def sync_targets(role_name: str, target_path: str) -> list[str]:
    """Every directory that the role's sync writes, in the order they are written; its own comes last."""
    beside = str(PurePosixPath(target_path).parent / _SHARED)
    return [beside, target_path] if role_name in ROLES_SENT_SHARED_FIRST else [target_path]


def sync_sources(role_name: str, ctx: Any) -> list[tuple[str, Any]]:
    """``(source path, context)`` pairs in the order they are sent; the context carries the target directory."""
    sources = [(path, ctx) for path in ctx.source_paths]
    for target in sync_targets(role_name, ctx.target_path)[:-1]:
        shared = copy.copy(ctx)
        shared.target_path = target
        sources.insert(0, (f"{_SHARED}/", shared))
    return sources
