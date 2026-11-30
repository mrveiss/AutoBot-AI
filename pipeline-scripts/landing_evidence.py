#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""AC-evidence recognition for the landing notes (#19520, #20825).

Split out of ``landing_notes.py`` to keep it under the file-size ceiling: the pure text rules that decide
whether a comment is a trusted AC evidence table, and the code/comment stripper every body scan shares.
``landing_notes`` re-exports every public name here, so ``landing_notes.is_trusted_evidence`` and the rest
keep resolving.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from github_api import TRUSTED_ASSOCIATIONS  # noqa: E402

from autobot_shared.html_comments import HTML_COMMENT_FLAGS, HTML_COMMENT_PATTERN  # noqa: E402

EVIDENCE_LABEL = "needs-ac-evidence"

_CODE_AND_COMMENTS_RE = re.compile(HTML_COMMENT_PATTERN + r"|```.*?```|~~~.*?~~~|`[^`\n]*`", HTML_COMMENT_FLAGS)


def strip_code_and_comments(body: str) -> str:
    """Remove HTML comments and code: GitHub links no keyword inside them."""
    return _CODE_AND_COMMENTS_RE.sub(" ", body or "")


def is_bot(user: Optional[Dict[str, Any]]) -> bool:
    user = user or {}
    return user.get("type") == "Bot" or str(user.get("login", "")).endswith("[bot]")


_AC_HEADER_RE = re.compile(r"^(?:acs?|ac\s*#|acceptance\s+criteri(?:on|a))$", re.I)
_EVIDENCE_HEADER_RE = re.compile(r"^evidence\b", re.I)
_DELIMITER_CELL_RE = re.compile(r"^:?-{3,}:?$")


def _cells(line: str) -> Optional[List[str]]:
    stripped = line.strip()
    if not stripped.startswith("|"):
        return None
    return [cell.strip() for cell in stripped.strip("|").split("|")]


def _is_evidence_header(cells: List[str]) -> bool:
    return any(_AC_HEADER_RE.match(c) for c in cells) and any(_EVIDENCE_HEADER_RE.match(c) for c in cells)


def has_evidence_table(body: str) -> bool:
    """A header with an AC cell and an Evidence cell, a delimiter row, and one body row."""
    lines = strip_code_and_comments(body).splitlines()
    for index in range(len(lines) - 2):
        header, delimiter, row = (_cells(line) for line in lines[index : index + 3])
        if header is None or delimiter is None or row is None:
            continue
        if all(_DELIMITER_CELL_RE.match(c) for c in delimiter) and _is_evidence_header(header):
            return True
    return False


def has_evidence_label(issue: Dict[str, Any]) -> bool:
    return EVIDENCE_LABEL in {label.get("name") for label in issue.get("labels") or []}


def is_trusted_evidence(comment: Dict[str, Any]) -> bool:
    """An AC evidence table from a non-bot OWNER/MEMBER/COLLABORATOR; anyone else is ignored."""
    if is_bot(comment.get("user")) or comment.get("author_association") not in TRUSTED_ASSOCIATIONS:
        return False
    return has_evidence_table(comment.get("body") or "")


def should_clear_label(event: Dict[str, Any]) -> bool:
    """Re-checks the workflow's ``if:``: the script never trusts the gate alone."""
    issue, comment = event.get("issue") or {}, event.get("comment") or {}
    if issue.get("pull_request") or not has_evidence_label(issue):
        return False
    return is_trusted_evidence(comment)
