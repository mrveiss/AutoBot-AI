#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fail when a ``# nosec`` annotation is unusable to bandit, or gives no reason (#13521, #13528, #15334).

Two shapes are unusable. The first puts prose where bandit expects test IDs; the
second strands the annotation on a line that carries no expression.

Bandit parses **everything** after ``nosec`` as a whitespace-separated list of
test IDs. A trailing explanation therefore becomes a list of bogus IDs and
bandit warns once per word::

    },  # nose<c> B105 - config dict; 'token_estimation' refers to counting

    WARNING Test in comment: config is not a test name or id, ignoring
    WARNING Test in comment: dict is not a test name or id, ignoring
    WARNING Test in comment: token_estimation is not a test name or id, ignoring

That matters because ``code-quality.yml`` runs bandit with no severity floor,
so its output is expected to be silent, and ``scripts/pr-preflight.sh`` treats
a non-empty bandit run as a failure. The result was a papercut that recurred:
it fired in three separate PRs on one day, each fixed a single file at a time.

The accepted forms keep the explanation and cost nothing::

    x = "auth:"  # nose<c> B105  # not a credential, a key prefix
    # Not a credential, a key prefix.
    x = "auth:"  # nose<c> B105

Both are silent and both still suppress. Verified rather than assumed — the
``- prose`` form emits 6 warnings on a one-line file, the two above emit 0.

Note the subtle consequence of the old form: ``# nose<c> B105 - explanation`` is
not as narrowly scoped as its author intended, because the parser discards the
unrecognised extras. It reads as scoped while behaving as ``# nose<c> B105``.

Orphaned annotations (#13528)
-----------------------------

The second shape sits on a line carrying only closing punctuation::

    "security": min(
        100, max(0, 78 + trend * 0.4 + random.uniform(-1, 1))
    ),  # nose<c> B311  # analytics variance noise

Bandit matches an annotation against the *parent* of the flagged node
(``node_visitor.visit_Str``) or against the node itself, so whether a closing
bracket is still inside that range is an accident of how the expression nests.
Measured on this tree: 36 of 40 such annotations happened to land inside the
range and 4 did not — those 4 findings were being reported and ignored. Every
one of them is one ``black`` run away from breaking, which is how they got
there: #9489 split lines that grew too long and carried the comment down.

The fix keeps both halves where they cannot drift apart::

    # Analytics variance noise, not cryptographic.
    "security": min(100, max(0, 78 + trend * 0.4 + random.uniform(-1, 1))),  # nose<c> B311

A comment already on its own line is not reflowed, and the bare annotation is
short enough that it no longer pushes the statement past the line limit.

A suppression states its reason (#15334)
----------------------------------------

The reason stands after a second ``#`` or in the comment line directly above, the two forms shown first. One that
stands before the suppression in the same comment counts too. A directive to another tool (``noqa``,
``type: ignore``) is no reason. Suppressions that had none when this began are listed in
``pipeline-scripts/nosec_reason_baseline.txt`` by file and line text, not by line number, which every edit above
would move. That list only shrinks: a suppression missing from it fails, and so does an entry that matches nothing.
A listed line found in another file counts as moved, so the file named in an entry can be out of date. Deleting one
listed line and adding the same line elsewhere therefore passes; the total still never grows, which
``repo_tests/nosec_reason_baseline_only_shrinks_15334_test.py`` holds against the merge base.

What it covers: comments in tracked ``*.py`` files. Suppressions in other file types are not read, and it cannot
tell whether a comment line above really speaks about the suppression.

Exit code:
  0 — every annotation is well-formed and gives a reason, or is listed as an old one without
  1 — at least one carries prose where IDs belong, sits on a closing bracket, gives no reason, or an entry is stale
  2 — git could not enumerate the tracked files; nothing was checked (#14896)
"""

from __future__ import annotations

import io
import logging
import re
import sys
import tokenize
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# scripts/ is not a Python package; put the repository root on the path so
# the canonical git-env scrub is importable when this runs as a bare hook.
sys.path.insert(0, str(REPO_ROOT))

from tools.lint._scan_helpers import (  # noqa: E402
    EmptyEnumeration,
    GitEnumerationFailed,
    configure_logging,
    tracked_paths,
)

logger = logging.getLogger(__name__)

# The suppression token followed by test IDs, then a separator and prose. The separator is
# what distinguishes this from a legitimate multi-ID annotation (``# nose<c> B603
# B607``), and from the accepted ``# nose<c> B105  # prose`` form, where the second
# ``#`` ends bandit's parse.
_MALFORMED = re.compile(r"#\s*nosec\s+(?:[A-Z]\d+)(?:[,\s]+[A-Z]\d+)*\s*[-–—:]+\s+\S")

# A bare suppression token with prose and no IDs at all — same failure, no ID to keep.
_MALFORMED_BARE = re.compile(r"#\s*nosec\s+(?![A-Z]\d+\b)(?!#)[A-Za-z]")

# An annotation stranded on a line that carries only closing punctuation (#13528).
_ORPHANED = re.compile(r"^\s*[\)\]\},]+\s*(?:,\s*)?#\s*nosec\b")

_MALFORMED_HINT = "prose follows the test IDs — bandit reads each word as a test id. Use '# nosec <IDS>  # <prose>'."
_ORPHANED_HINT = (
    "annotation sits on closing punctuation, not on the flagged expression. Put the prose on its own "
    "line above the statement and a bare '# nosec <IDS>' on the line bandit reports."
)

REASON_BASELINE = REPO_ROOT / "pipeline-scripts" / "nosec_reason_baseline.txt"
_SUPPRESSION = re.compile(r"#\s*nosec\b")
# Comments addressed to a tool. They say what is switched off, not why.
# What follows a dash is for the reader again: ``pragma: allowlist secret -- an action name``,
# ``noqa: S603 - fixed argv``.
_DIRECTIVE = re.compile(
    r"^(?:nosec\b.*"
    r"|(?:(?:noqa|nosemgrep)\b|(?:type|pragma|pylint|pyright|mypy|fmt|isort|ruff|canonical)\s*:).*?(?: (?:--|—|-) |$))",
    re.IGNORECASE,
)
_WORD = re.compile(r"[^\W\d_]{2,}")  # letters of any language
_NO_REASON_HINT = "the suppression gives no reason. Add one: '# nosec <IDS>  # <why this is safe>'."
_STALE_HINT = f"matches no suppression without a reason any more. Delete this line from {REASON_BASELINE.name}."

_MAX_REPORTED = 15


def _tracked_python_files() -> list[Path]:
    """Tracked ``*.py`` files; raises ``RuntimeError`` rather than returning ``[]``."""
    return [REPO_ROOT / rel for rel in tracked_paths(REPO_ROOT, "*.py")]


def _scan(is_bad, hint: str) -> list[str]:
    """Return one ``path:lineno: hint`` message per line ``is_bad`` accepts."""
    problems: list[str] = []
    for path in _tracked_python_files():
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for lineno, line in enumerate(lines, 1):
            if is_bad(line):
                problems.append(f"{path.relative_to(REPO_ROOT)}:{lineno}: {hint}")
    return problems


def _is_malformed(line: str) -> bool:
    return bool(_MALFORMED.search(line) or _MALFORMED_BARE.search(line))


def _is_orphaned(line: str) -> bool:
    return bool(_ORPHANED.match(line))


def find_malformed() -> list[str]:
    """Return one message per annotation bandit would mis-parse."""
    return _scan(_is_malformed, _MALFORMED_HINT)


def find_orphaned() -> list[str]:
    """Return one message per annotation stranded on closing punctuation."""
    return _scan(_is_orphaned, _ORPHANED_HINT)


def _is_reason(comment: str) -> bool:
    """Whether one of the ``#`` parts of *comment* says something to a reader."""
    return any(_WORD.search(_DIRECTIVE.sub("", part.strip())) for part in comment.split("#"))


def suppressions_without_reason(source: str) -> Iterator[str]:
    """The text of each line of *source* whose suppression comment gives no reason, on it or directly above."""
    lines = source.splitlines()
    own_line: dict[int, str] = {}  # a comment token with nothing before it, so not a "#" inside a string
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT and not token.line[: token.start[1]].strip():
            own_line[token.start[0]] = token.string
        if token.type != tokenize.COMMENT or not _SUPPRESSION.search(token.string) or _is_reason(token.string):
            continue
        if not _is_reason(own_line.get(token.start[0] - 1, "")):
            yield lines[token.start[0] - 1].strip()


def _found_without_reason() -> Counter[str]:
    found: Counter[str] = Counter()
    for path in _tracked_python_files():
        if not path.is_file():
            continue  # deleted in the working tree, or a link to a directory
        source = path.read_text(encoding="utf-8")
        if _SUPPRESSION.search(source):
            found.update(f"{path.relative_to(REPO_ROOT)}: {line}" for line in suppressions_without_reason(source))
    return found


def _line_texts(entries: Counter[str]) -> Counter[str]:
    return Counter(entry.partition(": ")[2] for entry in entries.elements())


def _beyond(entries: list[str], moved: Counter[str]) -> list[str]:
    """*entries* without the ones whose line only *moved* to another file."""
    left = Counter(moved)
    kept = []
    for entry in entries:
        text = entry.partition(": ")[2]
        if left[text]:
            left[text] -= 1
        else:
            kept.append(entry)
    return kept


def compare_with_baseline(found: Counter[str], listed: Counter[str]) -> list[str]:
    """One message per suppression that is not listed, and per listed one that is gone.

    A listed line that turns up in another file was moved. That is neither, so moving code needs no edit here.
    """
    new, stale = sorted((found - listed).elements()), sorted((listed - found).elements())
    moved = _line_texts(Counter(new)) & _line_texts(Counter(stale))
    return [f"{entry}\n    {_NO_REASON_HINT}" for entry in _beyond(new, moved)] + [
        f"{entry}\n    {_STALE_HINT}" for entry in _beyond(stale, moved)
    ]


def find_without_reason() -> list[str]:
    """Return one message per difference between the tree and the list of old suppressions without a reason."""
    entries = REASON_BASELINE.read_text(encoding="utf-8").splitlines()
    listed = Counter(entry for entry in entries if entry and not entry.startswith("#"))
    return compare_with_baseline(_found_without_reason(), listed)


def main() -> int:
    try:
        problems = find_malformed() + find_orphaned() + find_without_reason()
    except (EmptyEnumeration, GitEnumerationFailed) as exc:
        # git failing used to read as "no files" and pass (#14896).
        configure_logging(logger)
        logger.error("check_nosec_format: cannot enumerate tracked files, nothing was checked: %s", exc)
        return 2
    for problem in problems[:_MAX_REPORTED]:
        print(problem)
    if len(problems) > _MAX_REPORTED:
        print(f"... and {len(problems) - _MAX_REPORTED} more")
    if problems:
        print(f"\n{len(problems)} problem(s) with '# nosec' annotations (#13521, #13528, #15334)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
