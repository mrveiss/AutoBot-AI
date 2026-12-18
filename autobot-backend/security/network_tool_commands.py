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


def _any_case(word: str) -> str:
    """*word* as a regex that ignores letter case, one class per letter: no inline flag to scope or misread."""
    return "".join(f"[{c.upper()}{c.lower()}]" if c.isalpha() else re.escape(c) for c in word)


# `python`, `python3`, `python3.12`, any leading options, then `-m http.server` (or the Python 2 module). Each
# option token parses ONE way, so the match is linear in the command length (#22845; CodeQL py/redos):
# - a short-flag run ending in `W`/`X` takes the next word as its value (`-W ignore`, `-BW ignore`); attached,
#   the value is the rest of the token (`-Wignore`, `-BWignore`);
# - `--check-hash-based-pycs` takes one of its three values, which never start with `-`;
# - any other long option is one token; any other short option is one token that neither starts with `m`, `W`
#   or `X` nor ends with `W`/`X` (that run waits for its value), so `-BW` is never also a whole option.
# A `--check-hash-based-pycs` given no valid value is read as a plain option, so a following `-m` still counts:
# stricter than `script_file_check._PYTHON`, which takes any next word as its value (Python rejects the rest).
# Option letters are case-sensitive (`-x` takes no value, `-X` does); only the names ignore case, as before.
_PY_OPTION = (
    r"-[^\s\-mWX]*[WX]\s+\S+"  # a run ending in -W/-X, then its separate value
    r"|-[WX]\S+"  # -W/-X with the value attached
    r"|--check-hash-based-pycs\s+(?:default|always|never)"
    r"|--\S*"  # any other long option
    r"|-[^\s\-mWX](?:\S*[^\sWX])?"  # any other short option or run, not ending in W/X
)
HTTP_SERVER_RE = re.compile(
    rf"\b{_any_case('python')}[\d.]*(?:\s+(?:{_PY_OPTION}))*"
    rf"\s+-\w*m\s*(?:{_any_case('http.server')}|{_any_case('SimpleHTTPServer')})\b"
)

# #22845 AC3: a health probe of this host keeps its SAFE class. Only curl/wget, only a loopback URL whose path is
# empty or ends in a health segment (a side-effecting local GET such as `/admin/restart` is not a probe), in a
# strict character set (no `@`, `..`, `%`-led segment, query or shell metacharacters), and only read-only options
# qualify; anything else stays in the MODERATE network-tool class. `-L` is excluded: a loopback URL may redirect
# off the host.
# wget saves the body to a file unless `--spider`, and follows redirects unless `--max-redirect=0`: it needs both.
_LOOPBACK_URL_RE = re.compile(
    r"(?:https?://)?(?:localhost|127(?:\.\d{1,3}){3}|\[::1\])(?::\d{1,5})?"
    r"(?:/|/(?:[\w-][\w.%-]*/)*(?:health|healthz|healthcheck|ready|readyz|livez|ping|status)/?)?"
)
_PROBE_OPTIONS = {  # tool -> (short-flag run, long options, options it must carry)
    "curl": (
        re.compile(r"-[sSfIkv]+"),
        frozenset({"--silent", "--show-error", "--fail", "--head", "--insecure"}),
        frozenset(),
    ),
    "wget": (
        re.compile(r"-[qS]+"),
        frozenset({"--quiet", "--spider", "--server-response", "--max-redirect=0"}),
        frozenset({"--spider", "--max-redirect=0"}),
    ),
}


def is_local_health_probe(tokens: Sequence[str]) -> bool:
    """True for ``curl``/``wget`` with at least one URL, every URL a loopback health URL, every option read-only."""
    if not tokens or tokens[0] not in _PROBE_OPTIONS:
        return False
    short, long_options, required = _PROBE_OPTIONS[tokens[0]]
    args = tokens[1:]
    if not required.issubset(args):
        return False
    urls = [arg for arg in args if not arg.startswith("-")]
    options_ok = all(arg in long_options or short.fullmatch(arg) for arg in args if arg.startswith("-"))
    return bool(urls) and options_ok and all(_LOOPBACK_URL_RE.fullmatch(url) for url in urls)
