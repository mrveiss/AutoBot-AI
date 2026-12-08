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
import shlex
from typing import List, Optional, Tuple

from security.command_segments import UNTERMINATED_HEREDOC, command_segments, unparsed_segment_reasons
from security.docker_exec_check import docker_args, docker_escape_findings, split_or_fallback
from security.docker_unwrap import (
    _MAX_DEPTH,
    CONTAINER_CLIS,
    FORBIDDEN_CLIS,
    FORBIDDEN_KUBECTL_VERBS,
    OPAQUE_WRAPPERS,
    SHELL_BINARIES,
    WRAPPERS,
    container_cli_args,
    find_binary,
    first_word_in,
    strip_docker_quoting,
)

# Shell options that take a separate value (``bash -o pipefail -c ...``, ``--rcfile f``): not the script.
_SHELL_VALUE_OPTS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})
# fish runs the value of -C/--init-command as code before anything else (bash's -C is noclobber, a bool).
_FISH_CODE_OPTS = frozenset({"-C", "--init-command"})
# Opaque runners whose arguments are joined with spaces and run as a shell string.
_SHELL_STRING_RUNNERS = frozenset({"eval", "watch"})
# xargs options whose value is a separate token; -I takes the replace string, -i/--replace an optional one.
_XARGS_VALUE_OPTS = frozenset("-E -e -L -l -n -P -s -a -d --max-args --max-procs --max-lines".split())


def _mentions_cli(text: str) -> bool:
    """True when any container CLI appears as a word anywhere in ``text`` (the shared separator-aware split)."""
    return first_word_in(text, CONTAINER_CLIS) is not None


def _sets_c(tok: str, fish: bool) -> bool:
    """True when the option ``tok`` makes the shell run a string (``-c``, in a bundle too; fish ``--command``)."""
    short = tok.startswith("-") and not tok.startswith("--")
    return (short and "c" in tok[1:]) or (fish and tok == "--command")


def _option_values(tok: str, value_opts: frozenset) -> int:
    """Separate value tokens the option ``tok`` takes: one per ``o``/``O`` in a short bundle, in order."""
    if tok in value_opts:
        return 1
    if tok.startswith(("-", "+")) and not tok.startswith("--"):
        return sum(1 for char in tok[1:] if char in "oO")
    return 0


def _later_code(rest: List[str], fish: bool) -> bool:
    """True when tokens after a stray non-option set ``-c`` or name a container CLI: the line cannot be read."""
    return any(_sets_c(tok, fish) for tok in rest) or find_binary(rest, CONTAINER_CLIS) is not None


def shell_c_parts(tokens: List[str]) -> Optional[Tuple[Optional[str], List[str]]]:
    """``(the -c string, the args after it)`` of a shell command line (tokens start at the shell), or None.

    ``(None, rest)`` means a non-option came before ``-c`` was seen yet ``rest`` still sets ``-c`` or names a
    container CLI (``fish -d 3 -c ...``: an option value we do not know): unlocatable, so the caller denies.

    The string is the first non-option word once ``-c`` is set: option values (one per ``o``/``O`` of a
    bundle, ``--rcfile``...) and a lone ``--`` may sit between. fish also takes ``--command[=]STRING``.
    """
    fish = _is_fish(tokens)
    value_opts = _SHELL_VALUE_OPTS | (_FISH_CODE_OPTS if fish else frozenset())
    c_seen, i = False, 1
    while i < len(tokens):
        tok = tokens[i]
        if fish and tok.startswith("--command="):
            return tok.partition("=")[2], tokens[i + 1 :]
        if not tok.startswith(("-", "+")) or tok == "-":
            if c_seen:
                return tok, tokens[i + 1 :]
            rest = tokens[i + 1 :]  # a script path, no -c string, unless a later token says otherwise
            return (None, rest) if _later_code(rest, fish) else None
        c_seen = c_seen or _sets_c(tok, fish)
        i += 1 + _option_values(tok, value_opts)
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
    segments = command_segments(payload)
    found.extend(unparsed_segment_reasons(segments))
    for segment in segments:
        if segment != UNTERMINATED_HEREDOC:
            found.extend(container_cli_findings(segment, depth + 1))
    return found


def _xargs_option(tok: str, nxt: Optional[str], placeholders: set) -> int:
    """Record xargs' replace string in ``placeholders``; return the extra tokens the option ``tok`` consumes."""
    if tok == "-I" and nxt is not None:
        placeholders.add(nxt)
        return 1
    if tok.startswith("-I") and not tok.startswith("--"):
        placeholders.add(tok[2:])
    elif tok.startswith("-i") and len(tok) > 2:
        placeholders.add(tok[2:])
    elif tok.startswith("--replace="):
        placeholders.add(tok.partition("=")[2])
    return 1 if tok in _XARGS_VALUE_OPTS else 0


def _runner_command_unknowable(base: str, args: List[str]) -> bool:
    """True when the command word of an opaque runner cannot be known: missing, a placeholder or a wrapper/shell.

    Options are skipped (xargs': its value options; parallel/watch/eval: every ``-x`` token is a bool, so a
    mis-skipped value only shifts which word is judged, and a wrapper- or shell-shaped one is denied anyway).
    """
    placeholders, i = {"{}"}, 0
    while i < len(args) and args[i].startswith("-"):
        nxt = args[i + 1] if i + 1 < len(args) else None
        i += 1 + (_xargs_option(args[i], nxt, placeholders) if base == "xargs" else 0)
    if i >= len(args):
        return True
    word = args[i]
    return (
        word in placeholders
        or "{}" in word
        or (base == "parallel" and "{" in word)
        or os.path.basename(word) in WRAPPERS | SHELL_BINARIES
    )


def _opaque_findings(base: str, head: List[str], depth: int) -> List[str]:
    """Findings for a runner of an unknowable inner command (``xargs``...): a CLI word anywhere is denied.

    A shell behind it has its ``-c`` string re-checked; for ``eval`` / ``watch`` the arguments ARE a shell string.
    """
    # No command word, a placeholder filled from the input, or a wrapper/shell: the command is unknowable: deny.
    if _runner_command_unknowable(base, [strip_docker_quoting(t) for t in head[1:]]):
        return [f"{base} runs a command that cannot be known (missing, placeholder, wrapper or shell)"]
    rest, found = head[1:], []
    hit = find_binary(rest, CONTAINER_CLIS)
    if hit:
        found.append(f"Container CLI behind {base}, whose inner command cannot be known: {hit[0]}")
    shell = find_binary(rest, SHELL_BINARIES)
    found.extend(_cli_findings(shell, depth) if shell else [])
    if base in _SHELL_STRING_RUNNERS and rest:
        found.extend(_shell_findings(" ".join(rest), [], depth))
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
        found = [f for code in fish_init_commands(head) for f in _shell_findings(code, [], depth)]
        parts = shell_c_parts(head)
        if parts is None:
            return found
        if parts[0] is None:
            return found + [f"Shell -c string cannot be located before a non-option word: {head[0]}"]
        return found + _shell_findings(parts[0], parts[1], depth)
    if base in OPAQUE_WRAPPERS:
        return _opaque_findings(base, head, depth)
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
