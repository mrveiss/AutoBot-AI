# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22871: container-escape policy for every container CLI, behind any wrapper or ``sh -c``. Fails CLOSED.

The tables (wrappers, container CLIs, forbidden set) live in ``security.docker_unwrap``; nothing here
keeps a second list. Docker-grammar CLIs (docker, podman, docker-compose, nerdctl) get the escape-flag,
mount and nsenter checks; ctr, crictl and ``kubectl exec`` are forbidden outright; ``sh|bash|dash|zsh -c``
strings are split and re-checked, bounded by ``_MAX_DEPTH``; an opaque runner (``xargs``...) is denied
when a container CLI follows it.
"""

import os
import re
import shlex
from typing import List, Optional

from security.command_segments import command_segments
from security.docker_exec_check import docker_args, docker_escape_findings, split_or_fallback
from security.docker_unwrap import (
    _MAX_DEPTH,
    CONTAINER_CLIS,
    FORBIDDEN_CLIS,
    FORBIDDEN_KUBECTL_VERBS,
    OPAQUE_WRAPPERS,
    SHELL_BINARIES,
    container_cli_args,
    find_binary,
    strip_docker_quoting,
)

# Shell options that take a separate value (``bash -o pipefail -c ...``): that value is not the script.
_SHELL_VALUE_OPTS = frozenset({"-o", "+o", "-O", "+O"})


def _mentions_cli(text: str) -> bool:
    """True when any container CLI appears as a word anywhere in ``text``."""
    words = re.split(r"[^A-Za-z0-9_./-]+", text)
    return any(os.path.basename(w) in CONTAINER_CLIS for w in words if w)


def shell_c_payload(tokens: List[str]) -> Optional[str]:
    """The ``-c`` string of a shell command line (``tokens`` start at the shell), or None."""
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in _SHELL_VALUE_OPTS:
            i += 2
            continue
        if not tok.startswith(("-", "+")) or tok == "--":
            return None  # first positional is a script path: no -c string
        if not tok.startswith("--") and tok.startswith("-") and "c" in tok[1:]:
            return tokens[i + 1] if i + 1 < len(tokens) else None
        i += 1
    return None


def _shell_findings(payload: str, depth: int) -> List[str]:
    """Findings for a ``-c`` string: unparseable + mentions a CLI is denied, else each segment re-checked."""
    try:
        shlex.split(payload)
    except ValueError:
        return [f"Unparseable shell -c string mentions a container CLI: {payload!r}"] if _mentions_cli(payload) else []
    found: List[str] = []
    for segment in command_segments(payload):
        found.extend(container_cli_findings(segment, depth + 1))
    return found


def _cli_findings(head: List[str], depth: int) -> List[str]:
    """Findings for ``head`` (tokens from the container CLI / shell / opaque runner on)."""
    base = os.path.basename(strip_docker_quoting(head[0]))
    if base in FORBIDDEN_CLIS:
        return [f"Forbidden container runtime CLI: {base}"]
    if base == "kubectl":
        # Only the exec verb is forbidden. Any ``exec`` token fails closed, wherever global flags put it.
        return (
            ["Forbidden: kubectl exec"]
            if FORBIDDEN_KUBECTL_VERBS.intersection(map(strip_docker_quoting, head[1:]))
            else []
        )
    if base in SHELL_BINARIES:
        payload = shell_c_payload(head)
        return _shell_findings(payload, depth) if payload is not None else []
    if base in OPAQUE_WRAPPERS:
        hit = find_binary(head[1:], CONTAINER_CLIS)
        return [f"Container CLI behind {base}, whose inner command cannot be known: {hit[0]}"] if hit else []
    return []


def container_cli_findings(command: str, depth: int = 0) -> List[str]:
    """Every container-escape finding for one command (no separators; see ``command_segments``)."""
    if depth > _MAX_DEPTH:
        return [f"Shell -c nesting deeper than {_MAX_DEPTH}"]
    tokens = split_or_fallback(command)
    docker_tokens = docker_args(tokens)
    if docker_tokens is not None:
        return [f"Docker escape flag: {flag}" for flag in docker_escape_findings(docker_tokens, command)]
    head = container_cli_args(tokens)
    return _cli_findings(head, depth) if head else []
