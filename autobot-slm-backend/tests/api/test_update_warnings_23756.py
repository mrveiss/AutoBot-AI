# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A run's failed optional step reaches the node-sync answer and the update-all stage, redacted (#23756)."""

from __future__ import annotations

import json
from types import SimpleNamespace

from api._update_warnings import note_stage_warnings, playbook_node_response

_SECRET = "hunter2-very-secret"  # pragma: allowlist secret
_WARNING = "WARNING: optional media libraries were not installed on node"


def _result(success: bool = True, message: str = _WARNING) -> dict:
    return {"success": success, "output": "ok: [node] => {\n    " + f'"msg": {json.dumps(message)}' + "\n}\n"}


def test_a_successful_node_sync_carries_the_warning():
    response = playbook_node_response(_result(), "n1")
    assert response.success is True and response.warnings == [_WARNING]


def test_a_failed_node_sync_carries_it_too():
    response = playbook_node_response(_result(success=False), "n1")
    assert response.message.startswith("Playbook failed: ") and response.warnings == [_WARNING]


def test_a_clean_run_has_no_warning():
    assert playbook_node_response({"success": True, "output": "ok: [node]\n"}, "n1").warnings == []


def test_a_secret_in_a_warning_does_not_reach_the_panel():
    leak = f"WARNING: pip failed for password={_SECRET}"  # pragma: allowlist secret
    stage = SimpleNamespace(warnings=[])
    note_stage_warnings(stage, _result(message=leak))
    assert len(stage.warnings) == 1 and _SECRET not in stage.warnings[0]
