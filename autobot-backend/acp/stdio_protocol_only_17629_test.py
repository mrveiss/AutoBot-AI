# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``python -m acp`` writes protocol messages to stdout and nothing else (#17629).

A fresh interpreter, because what broke it happens at import: ``acp/__init__.py`` imported the server,
whose logger got a stdout handler before the entry point could send logs elsewhere.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404  # runs this interpreter on a constant module
import sys

from autobot_shared.paths import project_root
from testkit.isolated_child import isolated_child_env

_REQUESTS = [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}},
    {"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": "/", "mcpServers": []}},
]


def test_stdout_holds_protocol_lines_only(tmp_path):
    result = subprocess.run(  # nosec B603  # fixed argv, no shell
        [sys.executable, "-m", "acp"],
        input="".join(json.dumps(request) + "\n" for request in _REQUESTS),
        cwd=tmp_path,
        env=isolated_child_env(tmp_path, [project_root() / "autobot-backend", project_root()]),
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    messages = [json.loads(line) for line in result.stdout.splitlines()]  # any other line fails to parse
    assert [message["id"] for message in messages] == [1, 2]
    assert "ACP session created" in result.stderr  # logged, and not into the protocol
