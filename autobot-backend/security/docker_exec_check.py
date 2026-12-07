# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22844: detect when a ``docker run|create|exec`` may EXECUTE nsenter (host-namespace escape)."""

import os
from typing import List

# Flags whose value is an identifier docker never executes.
_NAME_FLAGS = frozenset({"--name", "-e", "--env", "--label", "-l", "--hostname", "-h"})
_NAME_EQ_PREFIXES = ("--name=", "--env=", "-e=", "--label=", "--hostname=")
_SHELLS = frozenset({"sh", "bash", "ash", "dash", "zsh"})


def _is_nsenter(word: str) -> bool:
    """True when ``word`` names the nsenter binary (bare or by path)."""
    return os.path.basename(word) == "nsenter"


def _is_data_value(tokens: List[str], i: int) -> bool:
    """True when ``tokens[i]`` is the value of a name-like flag (never executed by docker)."""
    if tokens[i - 1] in _NAME_FLAGS:
        return True
    return any(tokens[i].startswith(p) for p in _NAME_EQ_PREFIXES)


def _entrypoint_is_nsenter(tokens: List[str]) -> bool:
    """True when ``--entrypoint`` (``=`` or separate-arg form) names nsenter."""
    for i, tok in enumerate(tokens):
        if tok.startswith("--entrypoint=") and _is_nsenter(tok.split("=", 1)[1]):
            return True
        if tok == "--entrypoint" and i + 1 < len(tokens) and _is_nsenter(tokens[i + 1]):
            return True
    return False


def _shell_payload_has_nsenter(tokens: List[str]) -> bool:
    """True when the text after ``<shell> -c`` contains ``nsenter`` ANYWHERE.

    Shell syntax (``;``, ``&&``, ``(...)``, ``$(...)``) hides the word from a
    whitespace split and shell cannot be parsed statically, so this is a
    substring test that fails closed. Runtime construction (``n=nsent; ${n}er``)
    cannot be caught statically; the command-risk layer's other checks
    (privileged / cap-add / escape flags) are the backstop.
    """
    for i in range(len(tokens) - 2):
        if os.path.basename(tokens[i]) in _SHELLS and tokens[i + 1] == "-c":
            if any("nsenter" in t for t in tokens[i + 2 :]):
                return True
    return False


def _bare_nsenter_token(tokens: List[str]) -> bool:
    """True when any non-data token (after the verb) is nsenter by basename."""
    for i in range(2, len(tokens)):
        if _is_nsenter(tokens[i]) and not _is_data_value(tokens, i):
            return True
    return False


def docker_runs_nsenter(tokens: List[str]) -> bool:
    """#22844: True when docker may EXECUTE nsenter. Fails CLOSED.

    Flags any nsenter token except the value of a name-like flag (``--name``,
    ``-e``/``--env``, ``--label``/``-l``, ``--hostname``/``-h`` or their ``=``
    forms), plus nsenter ``--entrypoint`` and ``<shell> -c`` payload words. No
    flag table is needed to find the image, so an unknown flag can only flag
    MORE. Deliberate trade-off: ``docker run alpine echo nsenter`` is a false
    positive.
    """
    if len(tokens) < 3 or tokens[1] not in ("run", "create", "exec"):
        return False
    return _bare_nsenter_token(tokens) or _entrypoint_is_nsenter(tokens) or _shell_payload_has_nsenter(tokens)
