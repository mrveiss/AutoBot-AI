# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bytes-to-str decoding of a Redis reply has ONE home: ``decode_redis_value`` (#22825).

``autobot_shared/redis_utils.py`` owns ``decode_redis_value``: ``None`` stays ``None``, ``bytes`` are decoded
as UTF-8, anything else passes through. Every inline ``x.decode("utf-8") if isinstance(x, bytes) else ...``
is a private copy that can drift from it (and 170 of them had).

The tolerance is ZERO: the home file is the only place the spelling may appear, and ``_ALLOWED`` is empty. A
site that cannot import ``autobot_shared`` is not allowlisted here; it is reported to the maintainers.
``_PENDING_SAME_FILE_PR`` is a TEMPORARY set: files held by another open PR (same-file rule) that get
fixed there, after which the entry is deleted.

Limits, stated: this reads the text of git-tracked ``.py`` files, so a differently spelled decode (a
``try/except UnicodeDecodeError`` or ``str(x, "utf-8")``) is not seen; it pins the one spelling that was copied.
"""

from __future__ import annotations

import re

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

HOME = "autobot_shared/redis_utils.py"
THIS_FILE = "repo_tests/decode_redis_value_one_home_22825_test.py"

#: Justified inline copies: path -> reason. Empty by design (#22825: zero tolerated copies).
_ALLOWED: dict[str, str] = {}

#: Held by another open PR; removed when it lands (same-file rule). One deletion clears it.
_PENDING_REASON = "pending #23458 (same-file rule); removed when it lands"
_PENDING_SAME_FILE_PR: dict[str, str] = {
    "autobot-backend/api/codebase_analytics/index_dedup.py": _PENDING_REASON,
    "autobot-backend/api/codebase_analytics/progress_tracker.py": _PENDING_REASON,
}

#: ``<x>.decode("utf-8") if isinstance(<...>, bytes) else`` -- the copied spelling, however it wraps lines.
INLINE_DECODE = re.compile(r"\.decode\(\s*[\"']utf-?8[\"']\s*\)\s+if\s+isinstance\(\s*[^()]*?,\s*bytes\s*\)\s+else\b")


def inline_copies(text: str) -> int:
    """How many inline decode copies *text* holds."""
    return len(INLINE_DECODE.findall(text))


def _discover(root) -> list[str]:
    """Tracked ``.py`` files except this guard (its own fixtures spell the pattern); empty tree -> ``[]``."""
    try:
        found = tracked_paths(root, "*.py")
    except EmptyEnumeration:
        return []
    return [p for p in found if p != THIS_FILE]


#: Tracked .py files (9839 measured at the base). New declaration: pins ``floor=`` until it lands (#19676).
REACH = declare(
    "decode-redis-value-one-home-22825",
    discover=_discover,
    what="tracked python files",
    floor=9090,
    growth=1500,
)


def _holders() -> set[str]:
    root = repo_root()
    files = REACH.examined(root)
    holders = {rel for rel in files if inline_copies((root / rel).read_text(encoding="utf-8", errors="replace"))}
    REACH.completed(files, root)
    return holders


def test_no_inline_copy_outside_the_home_and_the_named_exceptions() -> None:
    allowed = set(_ALLOWED) | set(_PENDING_SAME_FILE_PR) | {HOME}
    stray = sorted(_holders() - allowed)
    assert not stray, "use autobot_shared.redis_utils.decode_redis_value (#22825); inline copies in:\n  " + "\n  ".join(
        stray
    )


def test_every_exception_still_holds_a_copy() -> None:
    """A stale entry fails as loudly as a missing one: delete it once its file is fixed."""
    stale = sorted((set(_ALLOWED) | set(_PENDING_SAME_FILE_PR)) - _holders())
    assert not stale, "entries whose file holds no inline copy any more (delete them):\n  " + "\n  ".join(stale)


def test_the_matcher_sees_the_home_so_an_empty_sweep_cannot_pass() -> None:
    """Population floor on the pattern itself: the home spells it once, so a matcher that drifted finds none."""
    assert inline_copies((repo_root() / HOME).read_text(encoding="utf-8")) >= 1


def test_matcher_flags_every_spelling_that_was_copied() -> None:
    flagged = (
        'x = v.decode("utf-8") if isinstance(v, bytes) else v',
        "x = v.decode('utf-8') if isinstance(v, bytes) else str(v)",
        '{(k.decode("utf-8") if isinstance(k, bytes) else k): 1 for k in ks}',
        'a = raw.decode("utf-8")\n    if isinstance(raw, bytes) else raw',
        'return json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)',
    )
    for text in flagged:
        assert inline_copies(text) == 1, text


def test_matcher_ignores_what_is_not_the_copied_spelling() -> None:
    clean = (
        "x = decode_redis_value(v)",
        'x = v.decode("utf-8")',
        'x = v.decode("latin-1") if isinstance(v, bytes) else v',
        "x = v if isinstance(v, bytes) else None",
    )
    for text in clean:
        assert inline_copies(text) == 0, text
