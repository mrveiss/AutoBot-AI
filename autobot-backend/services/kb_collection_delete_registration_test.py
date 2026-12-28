# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Both collection delete actions are registered server-only and admin-only (#21383, #17038).

Split from kb_collection_delete_action_21383_test.py to keep that file within the size ceiling.
"""

import os
import subprocess
import sys
from pathlib import Path

from services import kb_collection_delete_action as action
from services.approval_execution import _ADMIN_ONLY, _REGISTRY, _SERVER_ONLY

_BACKEND = Path(__file__).resolve().parents[1]


def test_registration_is_server_only_admin_only_for_both_actions():
    action.register_collection_delete_actions()
    for op in action.OPS:
        assert op.action in _REGISTRY and op.action in _SERVER_ONLY and op.action in _ADMIN_ONLY


def test_importing_the_approvals_router_registers_both_handlers_in_a_fresh_interpreter():
    names = [op.action for op in action.OPS]
    code = (
        "import api.approval_gates, services.approval_execution as e; "
        f"print(all(n in e._REGISTRY and n in e._SERVER_ONLY and n in e._ADMIN_ONLY for n in {names!r}))"
    )
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(_BACKEND), str(_BACKEND.parent)]),
    }
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        cwd=_BACKEND,
        env=env,
    )
    assert done.returncode == 0 and done.stdout.strip().endswith("True"), done.stderr[-800:]
