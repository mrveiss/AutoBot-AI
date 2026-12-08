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
from typing import List, Optional, Tuple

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

# Shell options that take a separate value (``bash -o pipefail -c ...``, ``--rcfile f``): not the script.
_SHELL_VALUE_OPTS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})
# fish runs the value of -C/--init-command as code before anything else (bash's -C is noclobber, a bool).
_FISH_CODE_OPTS = frozenset({"-C", "--init-command"})
# xargs options whose value is a separate token; -I takes the replace string, -i/--replace an optional one.
_XARGS_VALUE_OPTS = frozenset("-E -e -L -l -n -P -s -a -d --max-args --max-procs --max-lines".split())


def _mentions_cli(text: str) -> bool:
    """True when any container CLI appears as a word anywhere in ``text`` (quotes removed first)."""
    words = re.split(r"[^A-Za-z0-9_./-]+", strip_docker_quoting(text))
    return any(os.path.basename(w) in CONTAINER_CLIS for w in words if w)


def shell_c_parts(tokens: List[str]) -> Optional[Tuple[str, List[str]]]:
    """``(the -c string, the args after it)`` of a shell command line (tokens start at the shell), or None.

    The string is the first non-option word after ``-c``: other options and a lone ``--`` may sit between.
    """
    c_seen, i = False, 1
    value_opts = _SHELL_VALUE_OPTS | (_FISH_CODE_OPTS if _is_fish(tokens) else frozenset())
    while i < len(tokens):
        tok = tokens[i]
        short = tok.startswith(("-", "+")) and not tok.startswith("--") and len(tok) > 1
        c_seen = c_seen or (short and tok[0] == "-" and "c" in tok[1:])
        if tok in value_opts or (short and tok[-1] in "oO"):
            i += 2  # the option's value is not the script
        elif tok.startswith(("-", "+")) and tok != "-":
            i += 1
        elif c_seen:
            return tok, tokens[i + 1 :]
        else:
            return None  # first positional is a script path: no -c string
    return None


def _is_fish(tokens: List[str]) -> bool:
    return os.path.basename(strip_docker_quoting(tokens[0])) == "fish"


def fish_init_commands(tokens: List[str]) -> List[str]:
    """The code fish runs from ``-C X`` / ``--init-command X`` / ``--init-command=X`` (tokens start at fish)."""
    if not _is_fish(tokens):
        return []
    found = []
    for i, tok in enumerate(tokens[1:], start=1):
        if tok in _FISH_CODE_OPTS and i + 1 < len(tokens):
            found.append(tokens[i + 1])
        elif tok.startswith("--init-command="):
            found.append(tok.partition("=")[2])
    return found


def _shell_findings(payload: str, args: List[str], depth: int) -> List[str]:
    """Findings for a ``-c`` string: unparseable + mentions a CLI is denied, else each segment re-checked.

    The args after the string become ``$0 $1 ...``, so one naming a CLI (``sh -c '"$@"' _ docker run ...``)
    runs it where the string cannot show it: denied, whatever the string says (fail closed).
    """
    found = [f"Container CLI in the args of a shell -c string: {args[0]}"] if find_binary(args, CONTAINER_CLIS) else []
    try:
        shlex.split(payload)
    except ValueError:
        if _mentions_cli(payload):
            found.append(f"Unparseable shell -c string mentions a container CLI: {payload!r}")
        return found
    for segment in command_segments(payload):
        found.extend(container_cli_findings(segment, depth + 1))
    return found


def _xargs_runs_placeholder(args: List[str]) -> bool:
    """True when xargs' command word is a replace-string placeholder (``-I{} {} run ...``): unknowable."""
    placeholders, i = {"{}"}, 0
    while i < len(args):
        tok = args[i]
        if tok == "-I" and i + 1 < len(args):
            placeholders.add(args[i + 1])
            i += 1
        elif tok.startswith("-I") and not tok.startswith("--"):
            placeholders.add(tok[2:])
        elif tok.startswith("-i") and len(tok) > 2:
            placeholders.add(tok[2:])
        elif tok.startswith("--replace="):
            placeholders.add(tok.partition("=")[2])
        elif tok in _XARGS_VALUE_OPTS:
            i += 1
        elif not tok.startswith("-"):
            return tok in placeholders
        i += 1
    return False


def _opaque_findings(base: str, head: List[str]) -> List[str]:
    """Findings for a runner of an unknowable inner command (``xargs``...)."""
    # xargs -I{} {} run ...: the command word is a placeholder filled from stdin, so it is unknowable: deny.
    if base == "xargs" and _xargs_runs_placeholder([strip_docker_quoting(t) for t in head[1:]]):
        return ["xargs runs a command taken from its input (replace-string placeholder)"]
    hit = find_binary(head[1:], CONTAINER_CLIS)
    return [f"Container CLI behind {base}, whose inner command cannot be known: {hit[0]}"] if hit else []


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
        found = [f for code in fish_init_commands(head) for f in _shell_findings(code, [], depth)]
        parts = shell_c_parts(head)
        return found + (_shell_findings(parts[0], parts[1], depth) if parts is not None else [])
    if base in OPAQUE_WRAPPERS:
        return _opaque_findings(base, head)
    return []


def container_cli_findings(command: str, depth: int = 0) -> List[str]:
    """Every container-escape finding for one command (no separators; see ``command_segments``).

    Both paths always run: the docker path fails closed on an unknown wrapper flag by scanning every word,
    and that must not hide a ctr / kubectl / ``sh -c`` later in the same command.
    """
    if depth > _MAX_DEPTH:
        return [f"Shell -c nesting deeper than {_MAX_DEPTH}"]
    tokens = split_or_fallback(command)
    docker_tokens = docker_args(tokens)
    found = (
        [f"Docker escape flag: {flag}" for flag in docker_escape_findings(docker_tokens, command)]
        if docker_tokens is not None
        else []
    )
    head = container_cli_args(tokens)
    found.extend(_cli_findings(head, depth) if head else [])
    return list(dict.fromkeys(found))
