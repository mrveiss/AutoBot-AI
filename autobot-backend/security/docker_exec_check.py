# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22844: detect when a ``docker run|create|exec`` will EXECUTE nsenter (host-namespace escape)."""

import os
from typing import List

_DOCKER_VALUE_FLAGS = frozenset(
    {
        "--name",
        "-e",
        "--env",
        "-u",
        "--user",
        "-w",
        "--workdir",
        "-v",
        "--volume",
        "-p",
        "--publish",
        "--network",
        "--net",
    }
)
_SHELLS = frozenset({"sh", "bash"})


def _is_nsenter(word: str) -> bool:
    """True when ``word`` names the nsenter binary (bare or by path)."""
    return os.path.basename(word) == "nsenter"


def docker_runs_nsenter(tokens: List[str]) -> bool:
    """#22844: True when docker will EXECUTE nsenter (entrypoint, command, or ``sh -c`` payload)."""
    if len(tokens) < 3 or tokens[1] not in ("run", "create", "exec"):
        return False
    rest, i = [], 2
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--entrypoint" and i + 1 < len(tokens):
            tok, i = "--entrypoint=" + tokens[i + 1], i + 1
        if tok.startswith("--entrypoint="):
            if _is_nsenter(tok.split("=", 1)[1]):
                return True
        elif tok.startswith("-"):
            i += tok in _DOCKER_VALUE_FLAGS  # value-taking flag: skip its argument
        else:
            rest = tokens[i + 1 :]  # tokens[i] is the image / container; the rest is what docker runs
            break
        i += 1
    if rest and _is_nsenter(rest[0]):
        return True
    shell_c = len(rest) > 2 and os.path.basename(rest[0]) in _SHELLS and rest[1] == "-c"
    return shell_c and _is_nsenter((rest[2].split() or [""])[0])
