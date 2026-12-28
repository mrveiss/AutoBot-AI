# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one rule for what a code source id may look like (#17758, #22401).

It needs neither FastAPI nor the backend, so infrastructure scripts can use it
too. ``autobot-backend/api/source_scope.py`` builds the route parameter types on it
and explains why an unscoped key is refused.
"""

from __future__ import annotations

import re

#: A source id is a UUID string (``source_models.py``). This is deliberately
#: wider than a UUID pattern -- a legacy or seeded id need not be one -- and
#: deliberately narrower than "non-empty":
#:
#: * ``*``, ``?``, ``[``, ``]`` are Redis glob metacharacters, and these values
#:   reach ``SCAN MATCH`` patterns. ``source_id=*`` builds ``codebase:*:*``,
#:   which matches every project -- and on the delete path deletes them. That is
#:   #17758's destructive variant re-entered through the *value* rather than
#:   through the absence, so rejecting only the empty string does not close it.
#: * ``:`` is excluded so a source id can never spell a dimension tag. Prefixes
#:   are built as ``{prefix}{dimension}:{value}:``, and without this a crafted
#:   id could land in another dimension's namespace.
#: * ``/`` and ``\`` are excluded because these values also reach filesystem
#:   path joins via the source-root resolvers.
SOURCE_ID_PATTERN = r"^[A-Za-z0-9_.-]{1,128}$"
_SOURCE_ID_RE = re.compile(SOURCE_ID_PATTERN)


def require_source_id(source_id: "str | None", what: str) -> str:
    """Return *source_id*, or raise because an unscoped *what* is not an option.

    ``what`` names the thing that would otherwise be built unscoped, so the error
    says which boundary refused rather than only that one did.

    Rejects a malformed id as well as a missing one -- see ``SOURCE_ID_PATTERN``.
    A route can enforce the shape with ``SourceIdQuery``, but an internal caller
    bypasses the route, and the destructive paths are reached from both.
    """
    if not source_id:
        raise ValueError(f"refusing to build an unscoped {what} without a source_id (#17758)")
    # fullmatch: Python's ``$`` also matches before a final newline, which a route's pattern refuses.
    if not _SOURCE_ID_RE.fullmatch(source_id):
        raise ValueError(
            f"refusing to build a {what} from a malformed source_id (#17758): "
            "glob metacharacters, separators and colons are not permitted"
        )
    return source_id
