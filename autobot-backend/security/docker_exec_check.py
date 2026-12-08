# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22844: detect docker-escape shapes (nsenter execution, escape flags, root-equivalent mounts)."""

import os
import re
from typing import List, Optional

from security.docker_escape_flags import escape_flag_findings, volume_findings
from security.docker_unwrap import docker_args, split_or_fallback

__all__ = ["docker_args", "docker_escape_findings", "docker_runs_nsenter", "split_or_fallback"]

# Flags whose value is an identifier docker never executes (only valid BEFORE the image).
_NAME_FLAGS = frozenset({"--name", "-e", "--env", "--label", "--hostname"})
_NAME_EQ_PREFIXES = ("--name=", "--env=", "-e=", "--label=", "--hostname=")
_VERBS = ("run", "create", "exec")
_GROUPS = ("container", "compose")
# Docker global options that take a separate value / take none. Anything else fails closed.
_GLOBAL_VALUE_FLAGS = frozenset(
    {"--log-level", "-H", "--host", "-c", "--context", "--config", "--tlscacert", "--tlscert", "--tlskey", "-l"}
)
_GLOBAL_BOOL_FLAGS = frozenset({"--debug", "-D", "--tls", "--tlsverify", "-v", "--version"})
_EXPANSIONS = ("$(", "${", "$'", "`")
_DOLLAR_RE = re.compile(r"\$[A-Za-z_@*#?$!0-9-]")  # any parameter (named, special, positional) expands to anything
_GLOB_CHARS = "*?["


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


def _name_flags(tokens: List[str], verb: int) -> tuple:
    """``(flags, eq_prefixes)`` whose values are data. ``-l``/``-h`` only for run/create.

    For exec (any binary) ``-l``/``-h`` are not name flags, and for podman ``-l`` is a bool
    flag (``--latest``): the next token is the executed command, so no exemption.
    """
    flags, prefixes = set(_NAME_FLAGS), list(_NAME_EQ_PREFIXES)
    if tokens[verb] in ("run", "create"):
        short = ["-h"] if os.path.basename(tokens[0]) == "podman" else ["-l", "-h"]
        flags.update(short)
        prefixes.extend(f"{s}=" for s in short)
    return flags, tuple(prefixes)


def _exempt_indexes(tokens: List[str], verb: int) -> set:
    """Indexes of name-like flag values sitting before the image (data, never executed)."""
    flags, prefixes = _name_flags(tokens, verb)
    exempt: set = set()
    i = verb + 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in flags and i + 1 < len(tokens):
            exempt.add(i + 1)
            i += 2
        elif tok.startswith(prefixes):
            exempt.add(i)
            i += 1
        elif tok.startswith("-"):
            i += 1
        else:
            break  # first positional (the image, or an unknown flag's value): exemptions end
    return exempt


def _obfuscated(tokens: List[str], verb: int, command: str) -> bool:
    """Expansion or glob shapes whose runtime value cannot be bounded statically."""
    if "$'" in command:  # shlex consumes the quote of ANSI-C quoting, so check the raw string
        return True
    for tok in tokens[max(verb, 0) + 1 :]:
        if any(marker in tok for marker in _EXPANSIONS) or _DOLLAR_RE.search(tok):
            return True
        if any(ch in tok for ch in _GLOB_CHARS) and "ns" in tok.lower():
            return True
    return False


def docker_runs_nsenter(tokens: List[str], command: str = "") -> bool:
    """#22844: True when any token after the binary mentions ``nsenter``. Fails CLOSED.

    ``tokens`` come from ``docker_args`` (quotes/backslashes already removed). A token
    is exempt only when it is the value of a name-like flag (``--name``, ``-e``/``--env``,
    ``--label``/``-l``, ``--hostname``/``-h``, spaced or ``=``) located before the image,
    and only when the run|create|exec verb was positively identified; any unrecognised
    shape gets no exemption. Deliberate false positive: ``docker run alpine echo nsenter``.

    Argument shapes that build a command at runtime are treated as the forbidden shape
    too: a token after the verb containing ``$(``, ``${``, ``$'`` (also checked on the raw
    ``command``, as shlex eats that quote) or a backtick; and a glob character (``*?[``)
    in a token that also contains ``ns``. A glob that avoids the letters ``ns``
    (``n[s]enter``) is not detectable here; the escape-flag checks are the backstop.
    """
    verb = _verb_index(tokens)
    if _obfuscated(tokens, verb, command):
        return True
    exempt = _exempt_indexes(tokens, verb) if verb > 0 else set()
    return any("nsenter" in tok.lower() for i, tok in enumerate(tokens) if i > 0 and i not in exempt)


def docker_escape_findings(tokens: List[str], command: str = "") -> List[str]:
    """Every escape finding for a docker command (``tokens`` from ``docker_args``)."""
    found: List[Optional[str]] = [*escape_flag_findings(tokens), *volume_findings(tokens)]
    if docker_runs_nsenter(tokens, command):
        found.append("nsenter")
    return [f for f in found if f]
