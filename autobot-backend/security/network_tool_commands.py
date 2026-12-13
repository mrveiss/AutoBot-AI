# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22845: network exfiltration, scan and local-server tools that must never rate SAFE.

``curl``/``wget`` move data off the host, ``nmap``/``masscan`` scan other hosts, ``nc``/``ncat``/``netcat``
open or listen on sockets. They sit in ``MODERATE_RISK_COMMANDS`` (see ``security.command_patterns``) so the
command is audit-logged and needs approval. ``python -m http.server`` is argument-shaped (``python`` itself
stays SAFE), so it is a ``DangerousPattern`` whose regex lives here.
"""

import re
from typing import FrozenSet

NETWORK_TOOL_COMMANDS: FrozenSet[str] = frozenset({"curl", "wget", "nmap", "masscan", "nc", "ncat", "netcat"})

# `python`, `python3`, `python3.12`, any leading options, then `-m http.server` (or the Python 2 module).
# Options exclude a bare `m` start so each token matches one way: linear in the command length.
HTTP_SERVER_RE = re.compile(
    r"\bpython[\d.]*(?:\s+-[^\sm]\S*)*\s+-\w*m\s*(?:http\.server|SimpleHTTPServer)\b",
    re.IGNORECASE,
)
