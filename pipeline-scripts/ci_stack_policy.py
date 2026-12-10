# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Stack-only CI policy detection for the dispatch watchdog (#23032).

Per-PR CI is dispatched by the PR coordinator for a stack, never by a
``pull_request`` event. When no workflow declares that trigger, a PR head with
no runs is awaiting its stack by policy, not suffering a dispatch failure.
"""

from __future__ import annotations

from typing import Optional

import yaml
from ci_run_supersession import workflow_paths_matching

PR_TRIGGERS = frozenset({"pull_request", "pull_request_target"})
STACK_POLICY_DESCRIPTION = "no per-PR CI by policy — awaiting stack dispatch"


def declares_pr_trigger(text: str) -> bool:
    """True when the workflow's ``on:`` block can fire for a pull request.

    The parsed YAML is read, so a trigger named only in a comment does not count.
    PyYAML parses the bare key ``on`` as boolean ``True``. Text that cannot be
    parsed returns True: the absence of a trigger cannot be shown.
    """
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return True
    if not isinstance(doc, dict):
        return True
    triggers = doc.get("on", doc.get(True))
    if isinstance(triggers, str):
        return triggers in PR_TRIGGERS
    if isinstance(triggers, (list, dict)):
        if not all(isinstance(t, str) for t in triggers):
            return True  # malformed on: — absence of a trigger cannot be shown
        return any(t in PR_TRIGGERS for t in triggers)
    return triggers is not None


def stack_only_policy(workflow_dir: str) -> Optional[bool]:
    """True when no workflow declares a pull-request trigger; None when unreadable."""
    paths = workflow_paths_matching(workflow_dir, declares_pr_trigger)
    return None if paths is None else not paths
