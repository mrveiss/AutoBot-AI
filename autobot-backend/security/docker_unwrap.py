# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22844: find the docker/podman command inside sudo/env/exec/command wrappers. Fails CLOSED."""

import os
import re
import shlex
from typing import List, Optional, Tuple

DOCKER_BINARIES = frozenset({"docker", "podman", "docker-compose"})
# Per wrapper: flags that take a value, and flags that take none. Anything else is unknown.
_VALUE_FLAGS = {
    "sudo": frozenset(
        "-u -g -p -C -D -h -r -t -U --user --group --prompt --chdir --close-from --role --type "
        "--other-user --host".split()
    ),
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "exec": frozenset({"-a"}),
    "command": frozenset(),
}
_BOOL_FLAGS = {
    "sudo": frozenset(
        "-A -b -E -e -H -i -K -k -l -n -P -S -s -V -v --askpass --background --preserve-env --login "
        "--non-interactive --stdin --shell --set-home --reset-timestamp --remove-timestamp --list "
        "--validate --edit --preserve-groups".split()
    ),
    "env": frozenset({"-i", "-0", "-v", "--ignore-environment", "--null", "--debug"}),
    "exec": frozenset({"-c", "-l"}),
    "command": frozenset({"-p", "-v", "-V"}),
}
_ASSIGN_WRAPPERS = frozenset({"sudo", "env"})
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_MAX_DEPTH = 32
_KNOWN_HEADS = frozenset(_VALUE_FLAGS) | DOCKER_BINARIES


def split_or_fallback(command: str) -> List[str]:
    """``shlex.split``; on malformed quoting a whitespace split, so risk checks still run."""
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def strip_docker_quoting(token: str) -> str:
    """Delete quote and backslash characters (``ns''enter`` is nsenter); ``\\_`` is env -S's separator."""
    return token.replace("\\_", " ").replace("'", "").replace('"', "").replace("\\", "")


def _wrapper_flag(base: str, tok: str, nxt: Optional[str]) -> Optional[Tuple[int, Optional[str]]]:
    """``(tokens consumed, env -S value)`` for a wrapper flag, or None when it is unknown."""
    values, bools = _VALUE_FLAGS[base], _BOOL_FLAGS[base]
    if tok.startswith("--"):
        name, eq, val = tok.partition("=")
        if name in values:
            arg = val if eq else nxt
            return (1 if eq else 2, arg if name == "--split-string" else None) if arg is not None else None
        return (1, None) if name in bools else None
    for k, char in enumerate(tok[1:], 1):
        flag = "-" + char
        if flag in values:
            rest = tok[k + 1 :]
            arg = rest or nxt
            if arg is None:
                return None
            return (1 if rest else 2, arg if flag == "-S" and base == "env" else None)
        if flag not in bools:
            return None
    return (1, None)


def _after_wrapper(toks: List[str]) -> Tuple[Optional[List[str]], bool]:
    """``(tokens the wrapper runs, came from env -S)``; tokens None if a flag is unknown / nothing follows."""
    base = os.path.basename(toks[0])
    j = 1
    while j < len(toks):
        tok = toks[j]
        if tok == "--":
            return (toks[j + 1 :] or None), False
        if tok == "-" and base == "env":
            j += 1  # bare ``-`` is env's --ignore-environment
        elif tok.startswith("-") and len(tok) > 1:
            step = _wrapper_flag(base, tok, toks[j + 1] if j + 1 < len(toks) else None)
            if step is None:
                return None, False
            consumed, split = step
            if split is not None:
                return split_or_fallback(split) + toks[j + consumed :], True
            j += consumed
        elif base in _ASSIGN_WRAPPERS and "=" in tok:
            j += 1
        else:
            return toks[j:], False
    return None, False


def _find_binary(toks: List[str]) -> Optional[List[str]]:
    """Fail-closed scan: tokens from the first docker/podman/docker-compose basename on."""
    for k, tok in enumerate(toks):
        if os.path.basename(tok) in DOCKER_BINARIES:
            return toks[k:]
    return None


def _skip_assignments(toks: List[str]) -> List[str]:
    """Drop leading ``NAME=value`` tokens (shell assignments before the command)."""
    k = 0
    while k < len(toks) and _ASSIGN_RE.match(toks[k]):
        k += 1
    return toks[k:]


def _head_base(toks: List[str]) -> str:
    toks = _skip_assignments(toks)
    return os.path.basename(toks[0]) if toks else ""


def _scan(toks: List[str]) -> Optional[List[str]]:
    """Iterative wrapper walk, capped at ``_MAX_DEPTH`` hops (then fail closed)."""
    for _ in range(_MAX_DEPTH):
        toks = _skip_assignments(toks)
        if not toks:
            return None
        base = os.path.basename(toks[0])
        if base in DOCKER_BINARIES:
            return toks
        if base not in _VALUE_FLAGS:
            return None
        rest, from_split = _after_wrapper(toks)
        if not rest:
            return _find_binary(toks[1:])
        if from_split and any("$" in t for t in rest):
            return _find_binary(rest) or ["docker"] + rest[1:]  # -S payload expands at run time: treat as docker
        if from_split and _head_base(rest) not in _KNOWN_HEADS:
            return _find_binary(rest)  # unparseable -S payload: fail closed
        toks = rest
    return _find_binary(toks)


def docker_args(tokens: List[str]) -> Optional[List[str]]:
    """Normalised tokens starting at the docker binary, or None if not a docker command.

    An unknown wrapper flag, or a wrapper chain that ends without a binary, scans every
    remaining token for a docker/podman/docker-compose basename (fail closed).
    """
    return _scan([strip_docker_quoting(t) for t in tokens])
