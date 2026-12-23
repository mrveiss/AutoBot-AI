# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bytes-to-str decoding of a Redis reply has ONE home: ``decode_redis_value`` (#22825).

``autobot_shared/redis_utils.py`` owns ``decode_redis_value``: ``None`` stays ``None``, ``bytes`` are decoded
as UTF-8, anything else passes through. Every inline ``x.decode("utf-8") if isinstance(x, bytes) else ...``
is a private copy that can drift from it (179 in 87 files on main when they were converted, 2026-12-21).

The tolerance is ZERO and there is no exemption list: the home file is the only place the spelling may
appear. A site that cannot import ``autobot_shared`` is reported to the maintainers, never allowlisted here.

Covered spelling, exactly: ``<x>.decode("utf-8")`` (or ``'utf-8'`` / ``"utf8"``) followed by
``if isinstance(<x>, bytes) else``, on one line or wrapped over several. NOT covered, and still present
outside this PR's files (tracked as part B of #22825, not allowlisted here): the no-argument
``.decode() if isinstance(x, bytes) else x``; ``isinstance(x, (bytes, bytearray))`` (``decode_redis_value``
passes a ``bytearray`` through, so it is not behaviour-identical); and the two-statement
``if isinstance(x, bytes): x = x.decode(...)``. Widening the regex to a spelling is done in the PR that
converts the last copy of it. This reads text, so a differently shaped decode (``try/except
UnicodeDecodeError``, ``str(x, "utf-8")``) is not seen either.
"""

from __future__ import annotations

import re

from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

HOME = "autobot_shared/redis_utils.py"
THIS_FILE = "repo_tests/decode_redis_value_one_home_test.py"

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
    "decode-redis-value-one-home",
    discover=_discover,
    what="tracked python files",
    floor=9090,
    growth=1500,
)


def test_no_inline_copy_outside_the_home() -> None:
    root = repo_root()
    files = REACH.examined(root)
    stray = sorted(
        rel
        for rel in files
        if rel != HOME and inline_copies((root / rel).read_text(encoding="utf-8", errors="replace"))
    )
    REACH.completed(files, root)
    assert not stray, "use autobot_shared.redis_utils.decode_redis_value (#22825); inline copies in:\n  " + "\n  ".join(
        stray
    )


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
