# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which main-backend routes refuse everyone but an administrator (#17812).

A call is matched by its verb and its whole path against the routes as ``_served_routes`` serves them. Handlers that
disagree about one path, and a call that fits routes of both kinds, give no answer: never "open".

Only a dependency named in ``ADMIN_GATES`` counts. Every other dependency with "admin" in its name has to be in
``OPEN_ADMIN_NAMES``, so a new gate cannot read as an open route in silence.
"""

from __future__ import annotations

import re
from collections import defaultdict

from repo_tests._served_routes import VERBS, ServedRoutes
from repo_tests._unconnected_common import Tree

GENERATED_TYPES = "autobot-frontend/src/types/generated/api.ts"

#: Dependencies that answer 403 to a caller who is not an administrator.
ADMIN_GATES = frozenset(
    {
        "HUMAN_ADMIN_DEPENDENCIES",
        "_require_superadmin",
        "check_admin_mcp_tool_permission",
        "check_admin_permission",
        "require_admin_role",
        "require_platform_admin",
        "require_platform_admin_claim",
        "require_role(Role.SUPERADMIN)",  # a gate factory call counts as written, arguments and all
        "require_settings_admin",
    }
)
#: Gates no route names itself: they are reached through another dependency.
INDIRECT_GATES = frozenset({"require_platform_admin_claim"})
#: Dependencies named for administrators that let somebody else through, and why.
OPEN_ADMIN_NAMES = {
    "_require_secret_admin": "admits the owner or admin of one company",  # pragma: allowlist secret
    "provider_caller_is_admin": "answers False instead of refusing",
    "require_self_or_admin": "admits the user the route is about",
}
#: Stands for a call whose verb the reader could not see.
ANY_VERB = "*"
_PATH_BLOCK = re.compile(r'^    "(/[^"]*)": \{\n(.*?)^    \};', re.MULTILINE | re.DOTALL)
_OPERATION = re.compile(r'^        (\w+): operations\["([^"]+)"\]', re.MULTILINE)
_PARAMETER = re.compile(r"\$?\{[^}]*\}")
#: ``/runs${query ? `?${query}` : ''}``: a condition glued to a segment adds a query string, never a path.
_QUERY_SUFFIX = re.compile(r"(?<=[^/])\$\{[^}]*\?.*$", re.DOTALL)


def _one_parameter_form(path: str) -> str:
    return _PARAMETER.sub("{}", _QUERY_SUFFIX.sub("", path)).split("?")[0].rstrip("/") or "/"


def _agreed(answers: set[bool | None]) -> bool | None:
    return next(iter(answers)) if len(answers) == 1 else None


class AdminGates:
    """``requires_admin(verb, path)`` over every route the backend serves."""

    def __init__(self, tree: Tree) -> None:
        self.routes = ServedRoutes(tree)
        self.names_in_use: set[str] = set()
        answers: dict[tuple[str, str], set[bool]] = defaultdict(set)
        admin_named: set[str] = set()
        for handler in self.routes.handlers:
            gates = handler.gates & ADMIN_GATES
            self.names_in_use |= gates
            admin_named |= {name for name in handler.gates if "admin" in name.lower()}
            answers[handler.verb, _one_parameter_form(handler.path)].add(bool(gates))
        self.unlisted = admin_named - ADMIN_GATES - set(OPEN_ADMIN_NAMES)
        #: ``None`` for a path whose handlers disagree.
        self.verdicts = {route: _agreed(found) for route, found in answers.items()}
        self._by_shape: dict[tuple[str, int], list[str]] = defaultdict(list)
        for verb, path in self.verdicts:
            self._by_shape[verb, path.count("/")].append(path)

    def requires_admin(self, verb: str, path: str) -> bool | None:
        """Whether the route refuses an ordinary user; ``None`` when no route, or no one answer, is known.

        With ``ANY_VERB`` the answer is the one every verb of the path gives.
        """
        verbs = [known.upper() for known in VERBS] if verb == ANY_VERB else [verb]
        return _agreed(set().union(*(self._answers(known, path) for known in verbs)))

    def _answers(self, verb: str, path: str) -> set[bool | None]:
        """The answer of every route *verb* *path* may mean, ``None`` among them for one whose handlers disagree."""
        wanted = _one_parameter_form(path)
        if (verb, wanted) in self.verdicts:
            return {self.verdicts[verb, wanted]}
        segments = wanted.split("/")
        return {
            self.verdicts[verb, known]
            for known in self._by_shape.get((verb, wanted.count("/")), [])
            if all(a == b or "{}" in a or "{}" in b for a, b in zip(segments, known.split("/")))
        }

    def unknown_routes(self, tree: Tree) -> set[str]:
        """``VERB path`` for every route of the client types, and every served one, that has no one answer; and every
        router that could not be placed."""
        listed = {(verb, _one_parameter_form(path)) for verb, path in operations(tree)}
        unclear = {route for route in listed if self.requires_admin(*route) is None}
        unclear |= {route for route, answer in self.verdicts.items() if answer is None}
        return {f"{verb} {path}" for verb, path in unclear} | self.routes.unplaced


def operations(tree: Tree) -> set[tuple[str, str]]:
    """``(VERB, path)`` of the generated client types; empty when the file is not there."""
    if GENERATED_TYPES not in tree.paths:
        return set()
    paths = tree.text(GENERATED_TYPES).partition("export interface operations")[0]
    return {
        (verb.upper(), block.group(1))
        for block in _PATH_BLOCK.finditer(paths)
        for verb, _ in _OPERATION.findall(block.group(2))
    }
