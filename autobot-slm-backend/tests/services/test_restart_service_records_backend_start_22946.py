# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The node service restart records the backend's start time before it restarts, as the updater does (#22946).

Structural, because ``api.services`` needs the full SLM import stack: ``record_backend_start`` has its own
behavioural tests (test_record_backend_start_17421.py); this pins that the restart route calls it first.
"""

import ast
from pathlib import Path

_SERVICES = Path(__file__).resolve().parents[2] / "api" / "services.py"


def _calls_in_order(function_name: str) -> list[str]:
    tree = ast.parse(_SERVICES.read_text(encoding="utf-8"))
    func = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == function_name)
    calls = [n for n in ast.walk(func) if isinstance(n, ast.Call)]
    calls.sort(key=lambda c: (c.lineno, c.col_offset))
    return [c.func.id for c in calls if isinstance(c.func, ast.Name)]


def test_restart_service_records_the_backend_start_before_restarting() -> None:
    order = _calls_in_order("restart_service")
    assert "record_backend_start" in order
    assert order.index("record_backend_start") < order.index("_perform_port_aware_restart")
