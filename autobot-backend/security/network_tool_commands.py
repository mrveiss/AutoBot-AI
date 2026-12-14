# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22845: network exfiltration, scan and local-server tools that must never rate SAFE.

``curl``/``wget`` move data off the host, ``nmap``/``masscan`` scan other hosts, ``nc``/``ncat``/``netcat``
open or listen on sockets. They sit in ``MODERATE_RISK_COMMANDS`` (see ``security.command_patterns``) so the
command is audit-logged and needs approval. ``python -m http.server`` is argument-shaped (``python`` itself
stays SAFE), so it is a ``DangerousPattern`` whose regex lives here.
"""

import re
from typing import FrozenSet, Sequence

NETWORK_TOOL_COMMANDS: FrozenSet[str] = frozenset({"curl", "wget", "nmap", "masscan", "nc", "ncat", "netcat"})

# `python`, `python3`, `python3.12`, any leading options, then `-m http.server` (or the Python 2 module).
# `-W`/`-X` take a separate value (`-W ignore`, `-X dev`), so they consume the next token; attached
# (`-Wignore`) and other options are one token. Options exclude a bare `m` start, and `-W`/`-X` are told
# apart by the character after the letter, so each token matches one way: linear in the command length.
# Option letters are case-sensitive (`-x` takes no value, `-X` does); only the names ignore case, as before.
HTTP_SERVER_RE = re.compile(
    r"\b(?i:python)[\d.]*(?:\s+(?:-[WX]\s+\S+|-[WX]\S+|-[^\smWX]\S*))*"
    r"\s+-\w*m\s*(?i:http\.server|SimpleHTTPServer)\b"
)

# #22845 AC3: a health probe of this host keeps its SAFE class. Only curl/wget, only loopback URLs in a strict
# character set (no `@`, query or shell metacharacters), and only read-only options qualify; anything else stays
# in the MODERATE network-tool class. `-L` is excluded: a loopback URL may redirect off the host.
_LOOPBACK_URL_RE = re.compile(r"(?:https?://)?(?:localhost|127(?:\.\d{1,3}){3}|\[::1\])(?::\d{1,5})?(?:/[\w./%-]*)?")
_PROBE_OPTIONS = {
    "curl": (re.compile(r"-[sSfIkv]+"), frozenset({"--silent", "--show-error", "--fail", "--head", "--insecure"})),
    "wget": (re.compile(r"-[qS]+"), frozenset({"--quiet", "--spider", "--server-response"})),
}


def is_local_health_probe(tokens: Sequence[str]) -> bool:
    """True for ``curl``/``wget`` with at least one URL, every URL on loopback and every option read-only."""
    if not tokens or tokens[0] not in _PROBE_OPTIONS:
        return False
    short, long_options = _PROBE_OPTIONS[tokens[0]]
    args = tokens[1:]
    urls = [arg for arg in args if not arg.startswith("-")]
    options_ok = all(arg in long_options or short.fullmatch(arg) for arg in args if arg.startswith("-"))
    return bool(urls) and options_ok and all(_LOOPBACK_URL_RE.fullmatch(url) for url in urls)
