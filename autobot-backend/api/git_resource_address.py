# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The address of a git resource: ``git://<repository path>/<kind>/<identifier>`` (#23956).

The list route of the git bridge writes these addresses and the read and subscribe routes take them back,
so both directions live here. The repository is an absolute path, and a branch name may hold slashes; the
identifier is therefore percent-encoded, which leaves the last two parts of an address unambiguous.

An address says nothing about permission: the caller still checks the repository against its allow-list.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote, unquote

SCHEME = "git://"
KINDS = ("commit", "branch", "diff")


@dataclass(frozen=True)
class GitResourceAddress:
    """One commit, branch or diff (``base..head``) of the repository at *repo_path*."""

    repo_path: str
    kind: str
    identifier: str

    def __str__(self) -> str:
        return f"{SCHEME}{quote(self.repo_path)}/{self.kind}/{quote(self.identifier, safe='')}"

    @classmethod
    def parse(cls, uri: str) -> GitResourceAddress:
        """The address written as *uri*; raises ``ValueError`` with the reason when it is not one."""
        if not uri.startswith(SCHEME):
            raise ValueError("Only git:// URIs are supported")
        repo_path, *rest = uri.removeprefix(SCHEME).rsplit("/", 2)
        if len(rest) != 2 or not (repo_path and rest[1]):
            raise ValueError("Invalid git:// URI format. Expected: git://repo/type/identifier")
        if rest[0] not in KINDS:
            raise ValueError(f"Unknown resource type: {rest[0]}")
        return cls(unquote(repo_path), rest[0], unquote(rest[1]))
