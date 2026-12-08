#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``gh`` lookups behind ``audit_unwired_trackers``: the closed-tracker set and the audit-issue dedup keys.

Every lookup raises ``TrackerLookupError`` on failure or truncation, so "could not look" never reads
as "found nothing" (#21582).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

# Stdlib-only retry for every ``gh`` call (#22830); a bare ``python3 pipeline-scripts/...`` has no PYTHONPATH.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts" / "lib"))

from gh_retry import run_gh  # noqa: E402


class TrackerLookupError(RuntimeError):
    """A ``gh`` lookup failed, was unreadable or was truncated (#21582).

    An empty closed set makes ``scan`` skip every file (state != CLOSED), so a failed lookup would
    render as a clean audit. "Could not look" must not read as "found nothing".
    """


#: ``gh issue list --limit`` for closed issues. A result of exactly this size may be truncated, so it fails.
CLOSED_ISSUE_LIMIT = 10000
_CLOSED_ISSUES_CMD = [
    *("issue", "list", "--state", "closed", "--limit", str(CLOSED_ISSUE_LIMIT), "--json", "number"),
]
#: ``--limit`` for each audit-issue listing (open and closed); a result of exactly this size fails.
OPEN_AUDIT_ISSUE_LIMIT = 1000
# Unquoted, GitHub search drops the parentheses and matches nothing; quote the phrase and scope it to the title.
_AUDIT_QUERY = '"discovery(unwired-tracker)" in:title'


def _audit_cmd(state: str, fields: str) -> list[str]:
    return [
        *("issue", "list", "--state", state, "--search", _AUDIT_QUERY),
        *("--limit", str(OPEN_AUDIT_ISSUE_LIMIT), "--json", fields),
    ]


_OPEN_AUDIT_CMD = _audit_cmd("open", "number,title,body")
_CLOSED_AUDIT_CMD = _audit_cmd("closed", "number,title,body,stateReason,comments")


def _gh_json(cmd: list[str], timeout: int, what: str) -> list[dict]:
    """Run a ``gh ... --json`` listing; raise ``TrackerLookupError`` unless it yields a JSON list of objects."""
    try:
        out = run_gh(cmd, timeout=timeout).stdout
        data = json.loads(out)
    except (subprocess.SubprocessError, FileNotFoundError, json.JSONDecodeError) as e:
        raise TrackerLookupError(f"{what} failed or was unreadable ({e!r})") from e
    if not isinstance(data, list) or not all(isinstance(i, dict) for i in data):
        raise TrackerLookupError(f"{what} was not a list of objects")
    return data


#: A plain label listing (no search index, so no lag behind a create) of the issues this audit files.
_OPEN_FILED_CMD = [
    *("issue", "list", "--state", "open", "--label", "not-wired"),
    *("--limit", str(OPEN_AUDIT_ISSUE_LIMIT), "--json", "number,title"),
]


def audit_issue_number_for(title: str) -> Optional[int]:
    """Number of the OPEN audit issue titled exactly *title*, else None; ``TrackerLookupError`` if it cannot tell."""
    data = _gh_json(_OPEN_FILED_CMD, 60, "open not-wired issue list")
    if len(data) >= OPEN_AUDIT_ISSUE_LIMIT:
        raise TrackerLookupError(f"open not-wired list hit its {OPEN_AUDIT_ISSUE_LIMIT}-issue limit; some unseen")
    return next((item["number"] for item in data if item.get("title") == title), None)


def create_issue_once(args: list[str], title: str) -> Optional[int]:
    """``gh issue create *args*`` that a lost 502 reply cannot file twice (#22830); the new issue's number, else None.

    Before each repeat the open issues are searched for *title*: found = the earlier attempt landed, stop with it;
    the lookup failing = cannot tell, stop with the create's own failure (``CalledProcessError``).

    The landed check matches the exact title among open ``not-wired`` issues. A pre-existing issue of the same title
    reads as landed (acceptable: ``already_filed`` dedupes upstream). A title edit, or a close, between attempts is
    not seen.
    """
    found: list[int] = []

    def landed() -> bool:
        number = audit_issue_number_for(title)
        if number is not None:
            found.append(number)
        return number is not None

    result = run_gh(["issue", "create", *args], timeout=60, landed=landed)
    if found:
        return found[0]
    m = re.search(r"/issues/(\d+)", result.stdout)
    return int(m.group(1)) if m else None


def fetch_closed_tracker_set() -> set[int]:
    """One-shot fetch of all CLOSED issues so per-finding lookups are O(1).

    Raises ``TrackerLookupError`` when ``gh`` fails, its output is unusable, or it hit the limit.
    """
    data = _gh_json(_CLOSED_ISSUES_CMD, 120, "closed issue list")
    if len(data) >= CLOSED_ISSUE_LIMIT:
        raise TrackerLookupError(f"closed issue list hit its {CLOSED_ISSUE_LIMIT}-issue limit; older trackers unseen")
    try:
        return {item["number"] for item in data}
    except KeyError as e:
        raise TrackerLookupError(f"closed issue list item without a number ({e!r})") from e


_TRACKER_RE = re.compile(r"tracker #(\d+) closed prematurely")
_TITLE_STEM_RE = re.compile(r"wire in (\S+) \(tracker #")
_BODY_PATH_RE = re.compile(r"\[`([^`]+)`\]\(")
# A real deferral note is exactly the ``###`` heading line (horizontal whitespace only, one line, LF or CRLF); the issue
# template only mentions it inline in backticks.
_DEFERRAL_RE = re.compile(r"^### Wire-in deferred[ \t]*\r?$", re.MULTILINE)


def _audit_issue_key(item: dict) -> Optional[tuple[str, int]]:
    """``(module, tracker)`` of one audit issue; the module is the body's path link, else the title stem."""
    title = item.get("title") or ""
    if not (m := _TRACKER_RE.search(title)):
        return None
    found = _BODY_PATH_RE.search(item.get("body") or "") or _TITLE_STEM_RE.search(title)
    return (found.group(1) if found else ""), int(m.group(1))


def _is_deliberate_deferral(item: dict) -> bool:
    """True for a closed issue the owner dismissed: closed NOT_PLANNED, or carrying a ``### Wire-in deferred`` note."""
    if item.get("stateReason") == "NOT_PLANNED":
        return True
    texts = [item.get("body") or "", *((c or {}).get("body") or "" for c in item.get("comments") or [])]
    return any(_DEFERRAL_RE.search(t) for t in texts)


def _listed(state: str, cmd: list[str]) -> list[dict]:
    data = _gh_json(cmd, 60, f"{state} audit issue list")
    if len(data) >= OPEN_AUDIT_ISSUE_LIMIT:
        raise TrackerLookupError(f"{state} audit issue list hit its {OPEN_AUDIT_ISSUE_LIMIT}-issue limit; some unseen")
    return data


def existing_audit_issue_keys() -> set[tuple[str, int]]:
    """``(module, tracker)`` per audit issue that must not be re-filed (#22199).

    Open issues count, so do closed ones dismissed as NOT_PLANNED or carrying a deferral note. A closed
    COMPLETED issue without a note does not: its module is still unwired, which is a regression, so
    the audit files it again. Keyed per module so modules sharing a tracker do not shadow each other.
    """
    keys = {k for k in map(_audit_issue_key, _listed("open", _OPEN_AUDIT_CMD)) if k}
    for item in _listed("closed", _CLOSED_AUDIT_CMD):
        if _is_deliberate_deferral(item) and (k := _audit_issue_key(item)):
            keys.add(k)
    return keys


def ambiguous_stem_keys(findings: list[tuple[str, int]]) -> set[tuple[str, int]]:
    """``(stem, tracker)`` shared by more than one ``(file, tracker)`` finding: a stem alone cannot name a module."""
    seen: dict[tuple[str, int], set[str]] = {}
    for file, tracker in findings:
        seen.setdefault((Path(file).stem, tracker), set()).add(file)
    return {k for k, files in seen.items() if len(files) > 1}


def already_filed(
    file: str, tracker: int, filed: set[tuple[str, int]], ambiguous: frozenset | set = frozenset()
) -> bool:
    """True when an issue covers this module+tracker (by path, or by stem for a body-less issue).

    A stem key is honoured only when it names one module; if several findings share the stem it is in
    *ambiguous* and suppresses none of them (the issue filed now carries a path, so the next run dedups).
    """
    stem_key = (Path(file).stem, tracker)
    return (file, tracker) in filed or (stem_key in filed and stem_key not in ambiguous)
