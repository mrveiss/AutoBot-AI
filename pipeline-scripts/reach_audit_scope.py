#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the reach-floor staleness audit applies -- ONE definition for PR CI and the pre-board lane (#22147).

A floor the tree outgrew is stale, not lost: it fails where it is fixed (a merge train head, a landing stack tip, a
merge group) and only warns elsewhere (#19282, #22110). A push to main starts no CI (owner rule 2026-12-09), so
the stack that verifies the tree is where the merge that crossed the line goes red. ``ci.yml`` and
``dispatch-preboard-guards.yml`` both call this entry, so the lane judges a member head exactly as PR
CI does. Stdlib only: it runs before any environment is built.

The branch is ``GITHUB_HEAD_REF`` when set (a pull request), else the branch of ``GITHUB_REF`` (a
``workflow_dispatch``). The audit applies iff the branch starts with ``train-`` or ``stack/`` (#22843), or the event is
``merge_group``.

Usage: ``python3 pipeline-scripts/reach_audit_scope.py`` appends ``AUTOBOT_REACH_AUDIT=1`` to
``$GITHUB_ENV`` when it applies; one notice line is printed either way.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping

#: The variable ``repo_tests/_reach.py`` reads (its ``REACH_AUDIT_ENV``; a test asserts they are equal).
REACH_AUDIT_ENV = "AUTOBOT_REACH_AUDIT"
TRAIN_PREFIX = "train-"
#: A stack tip (#22843) is judged like a train head: a stale floor fails there, not first on main after landing.
STACK_PREFIX = "stack/"
_HEADS = "refs/heads/"


def branch_of(head_ref: str, ref: str) -> str:
    """The pull request's head branch, else the branch *ref* names (``""`` for a non-branch ref)."""
    if head_ref:
        return head_ref
    return ref[len(_HEADS) :] if ref.startswith(_HEADS) else ""


def audit_applies(event_name: str, head_ref: str, ref: str) -> bool:
    """True where a stale floor must fail: a train head, a stack tip (#22843), or a merge group."""
    return branch_of(head_ref, ref).startswith((TRAIN_PREFIX, STACK_PREFIX)) or event_name == "merge_group"


def decide(environ: Mapping[str, str]) -> bool:
    """:func:`audit_applies` over the ``GITHUB_*`` variables of the running step."""
    return audit_applies(
        environ.get("GITHUB_EVENT_NAME", ""), environ.get("GITHUB_HEAD_REF", ""), environ.get("GITHUB_REF", "")
    )


def main(environ: Mapping[str, str] = os.environ) -> int:
    applies = decide(environ)
    target = environ.get("GITHUB_ENV", "")
    if applies and not target:
        sys.stderr.write("GITHUB_ENV is not set; cannot enable the reach-floor audit\n")
        return 1
    if applies:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(f"{REACH_AUDIT_ENV}=1\n")
    state = "enforced" if applies else "warn-only"
    sys.stdout.write(f"reach-floor staleness audit: {state} (event={environ.get('GITHUB_EVENT_NAME', '')})\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
