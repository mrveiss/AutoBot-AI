# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22844: detect docker-escape shapes (nsenter execution, spaced host-namespace flags)."""

import os
import shlex
from typing import List, Optional

# Flags whose value is an identifier docker never executes (only valid BEFORE the image).
_NAME_FLAGS = frozenset({"--name", "-e", "--env", "--label", "-l", "--hostname", "-h"})
_NAME_EQ_PREFIXES = ("--name=", "--env=", "-e=", "--label=", "--hostname=", "-l=", "-h=")
_VERBS = ("run", "create", "exec")
_GROUPS = ("container", "compose")
_DOCKER_BINARIES = frozenset({"docker", "podman"})
# Wrapper commands unwrapped to find docker, with the flags that take a separate value.
_WRAPPER_VALUE_FLAGS = {
    "sudo": frozenset({"-u", "-g", "-h", "-p", "-r", "-t", "-C", "-U", "-D", "-R", "-T"}),
    "env": frozenset({"-u", "-C", "-S"}),
    "exec": frozenset(),
    "command": frozenset(),
}
# Docker global options that take a separate value / take none. Anything else fails closed.
_GLOBAL_VALUE_FLAGS = frozenset(
    {"--log-level", "-H", "--host", "-c", "--context", "--config", "--tlscacert", "--tlscert", "--tlskey", "-l"}
)
_GLOBAL_BOOL_FLAGS = frozenset({"--debug", "-D", "--tls", "--tlsverify", "-v", "--version"})
# Spaced forms (flag, value) the substring list in the caller cannot see.
_HOST_NS_FLAGS = frozenset({"--pid", "--ipc", "--uts", "--userns", "--network", "--net"})
_UNCONFINED = frozenset({"seccomp=unconfined", "apparmor=unconfined"})


def split_or_fallback(command: str) -> List[str]:
    """``shlex.split``; on malformed quoting a whitespace split, so risk checks still run."""
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _normalise(token: str) -> str:
    """Delete quote and backslash characters (shell removes them, so ``ns''enter`` is nsenter)."""
    return token.replace("'", "").replace('"', "").replace("\\", "")


def _past_wrapper(tokens: List[str], i: int) -> int:
    """Index of the command a wrapper (sudo/env/exec/command) at ``i`` runs."""
    base = os.path.basename(tokens[i])
    j = i + 1
    while j < len(tokens):
        tok = tokens[j]
        if tok.startswith("-"):
            j += 2 if tok in _WRAPPER_VALUE_FLAGS[base] else 1
        elif base == "env" and "=" in tok:
            j += 1
        else:
            break
    return j


def docker_args(tokens: List[str]) -> Optional[List[str]]:
    """Normalised tokens starting at the docker/podman binary, or None if not a docker command."""
    toks = [_normalise(t) for t in tokens]
    i = 0
    while i < len(toks):
        base = os.path.basename(toks[i])
        if base in _DOCKER_BINARIES:
            return toks[i:]
        if base not in _WRAPPER_VALUE_FLAGS:
            return None
        i = _past_wrapper(toks, i)
    return None


def _verb_index(tokens: List[str]) -> int:
    """Index of the run|create|exec verb after global options / group word, or -1.

    An UNKNOWN flag and the one token after it (maybe its value) are skipped unless
    that token is a verb. Anything unrecognised returns -1, which removes every
    exemption (fail closed).
    """
    i, maybe_value = 1, False
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith("-"):
            if tok in _GLOBAL_VALUE_FLAGS:
                i += 1
            maybe_value = tok not in _GLOBAL_VALUE_FLAGS and tok not in _GLOBAL_BOOL_FLAGS and "=" not in tok
        elif tok in _VERBS:
            return i
        elif tok in _GROUPS:
            maybe_value = False
        elif maybe_value:
            maybe_value = False
        else:
            return -1
        i += 1
    return -1


def _exempt_indexes(tokens: List[str], verb: int) -> set:
    """Indexes of name-like flag values sitting before the image (data, never executed)."""
    exempt: set = set()
    i = verb + 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in _NAME_FLAGS and i + 1 < len(tokens):
            exempt.add(i + 1)
            i += 2
        elif tok.startswith(_NAME_EQ_PREFIXES):
            exempt.add(i)
            i += 1
        elif tok.startswith("-"):
            i += 1
        else:
            break  # first positional (the image, or an unknown flag's value): exemptions end
    return exempt


def docker_runs_nsenter(tokens: List[str]) -> bool:
    """#22844: True when any token after the binary mentions ``nsenter``. Fails CLOSED.

    ``tokens`` come from ``docker_args`` (quotes/backslashes already removed). A token
    is exempt only when it is the value of a name-like flag (``--name``, ``-e``/``--env``,
    ``--label``/``-l``, ``--hostname``/``-h``, spaced or ``=``) located before the image,
    and only when the run|create|exec verb was positively identified; any unrecognised
    shape gets no exemption. Deliberate false positive: ``docker run alpine echo nsenter``.
    Runtime construction (``n=nsent; ${n}er``) cannot be seen statically; the escape-flag
    checks are the backstop.
    """
    verb = _verb_index(tokens)
    exempt = _exempt_indexes(tokens, verb) if verb > 0 else set()
    return any("nsenter" in tok.lower() for i, tok in enumerate(tokens) if i > 0 and i not in exempt)


def docker_escape_pairs(tokens: List[str]) -> List[str]:
    """Spaced/attached escape flags the caller's substring list misses (``--pid host``, ``-v /:/x``)."""
    found = []
    for flag, val in zip(tokens, tokens[1:]):
        if flag in _HOST_NS_FLAGS and val == "host":
            found.append(f"{flag} host")
        elif flag in ("-v", "--volume") and val.startswith("/:"):
            found.append(f"{flag} /:")
        elif flag == "--device" or (flag == "--security-opt" and val in _UNCONFINED):
            found.append(f"{flag} {val}")
    found.extend("-v /:" for tok in tokens if tok.startswith("-v/:"))
    return found
