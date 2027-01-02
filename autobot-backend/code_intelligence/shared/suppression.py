# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Suppression comments (``# nosec``, ``# noqa``) for the code analyzers (#24524).

A rule describes itself with a set of codes: the ``B``/``S`` numbers other tools
use for the same thing, :data:`SECURITY_RULE` for a security rule (only those obey
``# nosec``) and :data:`SECRET_RULE` for a credential rule.
"""

import io
import re
import tokenize
from typing import Any, Callable, Dict, FrozenSet, Iterable, List

SECURITY_RULE = "security"
SECRET_RULE = "secret"  # nosec B105  # names a kind of rule  # pragma: allowlist secret

_NOSEC_RE = re.compile(r"#\s*nosec\b(?P<codes>(?:[\s:,]*B\d{3})*)")
_NOQA_RE = re.compile(r"#\s*noqa\b(?P<colon>\s*:(?P<codes>[^#]*))?", re.IGNORECASE)
_ALLOWLIST_RE = re.compile(r"#\s*pragma:\s*allowlist secret")


class ScanResults(list):
    """Findings of a scan, with the number a comment suppressed and the files no rule could read."""

    suppressed_findings: int = 0
    files_not_analysed: int = 0
    #: Set when a file was read and parsed and a rule then failed on it.
    rule_failed: bool = False

    def absorb(self, other: List[Any]) -> None:
        """Add the findings and the counts of *other*."""
        self.extend(other)
        self.suppressed_findings += getattr(other, "suppressed_findings", 0)
        self.files_not_analysed += getattr(other, "files_not_analysed", 0)


def keep_suppressed_count(source: List[Any], filtered: List[Any]) -> ScanResults:
    """*filtered* carrying the counts of the *source* it was cut from."""
    results = ScanResults(filtered)
    results.suppressed_findings = getattr(source, "suppressed_findings", 0)
    results.files_not_analysed = getattr(source, "files_not_analysed", 0)
    return results


def _line_comments(source: str) -> Dict[int, str]:
    """Comment text by line number; a ``#`` inside a string is not a comment."""
    comments: Dict[int, str] = {}
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                comments[token.start[0]] = token.string
    except (tokenize.TokenError, SyntaxError):
        return comments
    return comments


def _is_suppressed(comment: str, codes: FrozenSet[str]) -> bool:
    nosec = _NOSEC_RE.search(comment) if SECURITY_RULE in codes else None
    if nosec:
        named = set(re.findall(r"B\d{3}", nosec.group("codes")))
        if not named or named & codes:
            return True
    if SECRET_RULE in codes and _ALLOWLIST_RE.search(comment):
        return True
    noqa = _NOQA_RE.search(comment)
    if not noqa:
        return False
    return not noqa.group("colon") or bool(set(re.findall(r"[A-Z]+\d+", noqa.group("codes"))) & codes)


def drop_suppressed(
    findings: List[Any],
    source: str,
    codes_of: Callable[[Any], FrozenSet[str]],
    lines_of: Callable[[Any], Iterable[int]],
) -> ScanResults:
    """*findings* without those whose own line carries a matching suppression comment."""
    results = ScanResults()
    comments = _line_comments(source) if findings else {}
    for finding in findings:
        codes = codes_of(finding)
        if any(_is_suppressed(comments.get(line, ""), codes) for line in set(lines_of(finding))):
            results.suppressed_findings += 1
        else:
            results.append(finding)
    return results
