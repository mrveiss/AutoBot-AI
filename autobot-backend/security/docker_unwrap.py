# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22844: find the docker/podman command inside sudo/env/exec/command wrappers. Fails CLOSED."""

import os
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


def split_or_fallback(command: str) -> List[str]:
    """``shlex.split``; on malformed quoting a whitespace split, so risk checks still run."""
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def normalise(token: str) -> str:
    """Delete quote and backslash characters (shell removes them, so ``ns''enter`` is nsenter)."""
    return token.replace("'", "").replace('"', "").replace("\\", "")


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


def _after_wrapper(toks: List[str]) -> Optional[List[str]]:
    """Tokens a wrapper at ``toks[0]`` runs, or None if a flag is unknown / nothing follows."""
    base = os.path.basename(toks[0])
    j = 1
    while j < len(toks):
        tok = toks[j]
        if tok == "--":
            return toks[j + 1 :] or None
        if tok.startswith("-") and len(tok) > 1:
            step = _wrapper_flag(base, tok, toks[j + 1] if j + 1 < len(toks) else None)
            if step is None:
                return None
            consumed, split = step
            if split is not None:
                return split_or_fallback(split) + toks[j + consumed :]
            j += consumed
        elif base in _ASSIGN_WRAPPERS and "=" in tok:
            j += 1
        else:
            return toks[j:]
    return None


def _find_binary(toks: List[str]) -> Optional[List[str]]:
    """Fail-closed scan: tokens from the first docker/podman/docker-compose basename on."""
    for k, tok in enumerate(toks):
        if os.path.basename(tok) in DOCKER_BINARIES:
            return toks[k:]
    return None


def _scan(toks: List[str]) -> Optional[List[str]]:
    if not toks:
        return None
    base = os.path.basename(toks[0])
    if base in DOCKER_BINARIES:
        return toks
    if base not in _VALUE_FLAGS:
        return None
    rest = _after_wrapper(toks)
    return _scan(rest) if rest else _find_binary(toks[1:])


def docker_args(tokens: List[str]) -> Optional[List[str]]:
    """Normalised tokens starting at the docker binary, or None if not a docker command.

    An unknown wrapper flag, or a wrapper chain that ends without a binary, scans every
    remaining token for a docker/podman/docker-compose basename (fail closed).
    """
    return _scan([normalise(t) for t in tokens])
