# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The history notes the backend writes and the version panel translates stay in step (#20711).

``WorkflowVersionHistory.vue`` matches the three system notes by their exact text; a change to a backend
constant without the panel (or the reverse) would silently show the raw English note.
"""

import ast

from repo_tests._paths import repo_root

from tools.lint import _parse_cache as parse_cache

ROOT = repo_root()
VERSIONING = ROOT / "autobot-backend/services/workflow_automation/versioning.py"
PANEL = ROOT / "autobot-frontend/src/components/workflow/WorkflowVersionHistory.vue"
NOTE_CONSTANTS = ("INITIAL_VERSION_NOTE", "NOTIFICATION_NOTE", "RESTORED_NOTE_PREFIX")


def _constants() -> dict:
    found = {}
    for node in parse_cache.parse(VERSIONING.read_text(encoding="utf-8"), str(VERSIONING)).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            found.update({t.id: node.value.value for t in node.targets if isinstance(t, ast.Name)})
    return found


def test_every_backend_note_constant_appears_in_the_version_panel():
    constants, panel = _constants(), PANEL.read_text(encoding="utf-8")
    assert set(NOTE_CONSTANTS) <= set(constants), "a backend note constant was renamed or removed"
    for name in NOTE_CONSTANTS:
        assert (
            f"'{constants[name]}'" in panel or f"/^{constants[name]} " in panel
        ), f"{name} is not matched by the panel"
