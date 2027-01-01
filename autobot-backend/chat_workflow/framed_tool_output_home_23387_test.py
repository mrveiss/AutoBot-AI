# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The tool-result frame has one home, ``autobot_shared.prompt_rules`` (#23387).

Read from the source: importing ``manager`` needs the whole chat stack.
"""

import ast
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
_HOME = "autobot_shared.prompt_rules"


def _sources_of(relative: str, name: str) -> list[str]:
    tree = ast.parse((_BACKEND / relative).read_text(encoding="utf-8"))
    return [
        node.module or ""
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and any(alias.name == name for alias in node.names)
    ]


@pytest.mark.parametrize("caller", ["chat_workflow/manager.py", "services/realtime_mcp_bridge.py"])
def test_a_caller_imports_the_frame_from_its_home(caller):
    assert _sources_of(caller, "framed_tool_output") == [_HOME]


def test_the_loop_module_no_longer_passes_the_name_on():
    assert _sources_of("chat_workflow/tool_call_loop.py", "framed_tool_output") == []
