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


def scoped_prefix(prefix: str, scope: "str | None", scope_name: str = "source_id") -> str:
    """A task-result prefix for ONE value of whatever dimension scopes it (#17758).

    Most callers scope by ``source_id``; ``code_intelligence``'s security score
    scopes by the required ``path`` it analyses. The dimension differs, the
    defect does not: one key per prefix means any ``*/cached`` endpoint serves
    whichever request ran last, whatever distinguishes those requests.

    Raising on a falsy scope is the point -- it makes the global key
    unconstructible, so the ``f"...{x}:" if x else PREFIX`` shape cannot come
    back through a new call site.
    """
    if not scope:
        raise ValueError(f"a task-result prefix requires a {scope_name} (#17758); refusing to build a global key")
    return f"{prefix}{scope_name}:{scope}:"


def source_scoped_prefix(prefix: str, source_id: "str | None") -> str:
    """The task-result prefix for ONE code source (#17758).

    ``{prefix}latest_task_id`` is a single key. Every ``*/cached`` endpoint
    reading it on a fixed prefix therefore serves whichever source scanned last,
    which is the cross-project leak #17758 reports -- and the matching
    ``*/analyze`` starter wrote it there, so scoping one side without the other
    just makes a scoped reader miss an unscoped writer.

    Both sides call this, so they cannot diverge. It **raises** on a falsy
    ``source_id`` rather than returning the unscoped prefix: the
    ``f"...{source_id}:" if source_id else PREFIX`` shape that appears elsewhere
    in this repo is the same leak with a narrower trigger, reappearing whenever
    the parameter is omitted.
    """
    # #17758: through `require_source_id`, so the SHAPE is checked and not only
    # the emptiness. `scoped_prefix` cannot apply this charset itself -- a `path`
    # dimension legitimately contains `/` and `:` -- so the source-specific
    # wrapper is where the source-specific rule belongs.
    return scoped_prefix(prefix, require_source_id(source_id, "task-result prefix"), "source_id")
