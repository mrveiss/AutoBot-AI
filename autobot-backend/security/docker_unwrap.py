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


def _resolve_long(base: str, name: str) -> Optional[str]:
    """Full long-option name for ``name`` (exact, or an unambiguous prefix as getopt_long allows)."""
    opts = _VALUE_FLAGS[base] | _BOOL_FLAGS[base]
    if name in opts:
        return name
    hits = {o for o in opts if o.startswith("--") and o.startswith(name)}
    return next(iter(hits)) if len(hits) == 1 and len(name) > 2 else None


def _wrapper_flag(base: str, tok: str, nxt: Optional[str]) -> Optional[Tuple[int, bool]]:
    """``(tokens consumed, is env -S)`` for a wrapper flag, or None when it is unknown / lacks its value."""
    values, bools = _VALUE_FLAGS[base], _BOOL_FLAGS[base]
    if tok.startswith("--"):
        name, eq, val = tok.partition("=")
        full = _resolve_long(base, name)
        if full in values:
            arg = val if eq else nxt
            return (1 if eq else 2, full == "--split-string") if arg is not None else None
        return (1, False) if full in bools else None
    for k, char in enumerate(tok[1:], 1):
        flag = "-" + char
        if flag in values:
            rest = tok[k + 1 :]
            if not rest and nxt is None:
                return None
            return (1 if rest else 2, flag == "-S" and base == "env")
        if flag not in bools:
            return None
    return (1, False)


def _split_payload(raw_tok: str, raw_nxt: Optional[str], consumed: int) -> List[str]:
    """Split an ``env -S`` payload (from the RAW tokens) with shlex, so its own quotes are honoured."""
    if consumed == 2:
        payload = raw_nxt or ""
    elif raw_tok.startswith("--"):
        payload = raw_tok.partition("=")[2]
    else:
        payload = raw_tok.split("S", 1)[1]
    return split_or_fallback(payload.replace("\\_", " "))


def _after_wrapper(raw: List[str]) -> Tuple[Optional[List[str]], bool]:
    """``(raw tokens the wrapper runs, came from env -S)``; None if a flag is unknown / nothing follows."""
    toks = [strip_docker_quoting(t) for t in raw]
    base = os.path.basename(toks[0])
    j = 1
    while j < len(toks):
        tok = toks[j]
        if tok == "--":
            return (raw[j + 1 :] or None), False
        if tok == "-" and base == "env":
            j += 1  # bare ``-`` is env's --ignore-environment
        elif tok.startswith("-") and len(tok) > 1:
            step = _wrapper_flag(base, tok, toks[j + 1] if j + 1 < len(toks) else None)
            if step is None:
                return None, False
            consumed, is_split = step
            if is_split:
                nxt = raw[j + 1] if j + 1 < len(raw) else None
                return _split_payload(raw[j], nxt, consumed) + raw[j + consumed :], True
            j += consumed
        elif base in _ASSIGN_WRAPPERS and "=" in tok:
            j += 1
        else:
            return raw[j:], False
    return None, False


def _find_binary(toks: List[str]) -> Optional[List[str]]:
    """Fail-closed scan: normalised tokens from the first docker/podman/docker-compose word on.

    A token carrying whitespace (an unsplit ``env -S`` payload) is split into its words first.
    """
    flat: List[str] = []
    for tok in toks:
        words = split_or_fallback(tok) if re.search(r"\s", tok) else [tok]
        flat.extend(strip_docker_quoting(w) for w in words)
    for k, word in enumerate(flat):
        if os.path.basename(word) in DOCKER_BINARIES:
            return flat[k:]
    return None


def _skip_assignments(toks: List[str]) -> List[str]:
    """Drop leading ``NAME=value`` tokens (shell assignments before the command)."""
    k = 0
    while k < len(toks) and _ASSIGN_RE.match(strip_docker_quoting(toks[k])):
        k += 1
    return toks[k:]


def _head_base(toks: List[str]) -> str:
    toks = _skip_assignments(toks)
    return os.path.basename(strip_docker_quoting(toks[0])) if toks else ""


def _scan(toks: List[str]) -> Optional[List[str]]:
    """Iterative wrapper walk, capped at ``_MAX_DEPTH`` hops (then fail closed)."""
    for _ in range(_MAX_DEPTH):
        toks = _skip_assignments(toks)
        if not toks:
            return None
        base = os.path.basename(strip_docker_quoting(toks[0]))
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
    found = _scan(list(tokens))
    return [strip_docker_quoting(t) for t in found] if found is not None else None
