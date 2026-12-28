# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a package declares of an HTTP route, and what its handler is given (#18015).

A route is declared in the manifest's ``routes`` and filled from code with
:meth:`~autobot_shared.plugin_sdk.route_registry.RouteRegistry.register`. The handler is a coroutine that takes
one :class:`PackageRequest` and returns JSON data. It is given no request object of the web framework, no header,
cookie or token; the base signs the caller in and applies ``access`` before it runs.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from autobot_shared.auth.permissions import Permission

ADMIN_ACCESS = "admin"
USER_ACCESS = "user"
_MAX_PATH_CHARS = 200
_LITERAL = re.compile(r"[A-Za-z0-9_~-][A-Za-z0-9._~-]*")  # so never ".", ".." or anything percent-encoded
_PARAMETER = re.compile(r"\{[a-z_][a-z0-9_]*\}")


class PackageRoute(BaseModel):
    """One route a package declares. ``access`` left out is the strictest; there is no value for "anyone"."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str
    access: str = ADMIN_ACCESS

    @field_validator("path")
    @classmethod
    def _safe_path(cls, value: str) -> str:
        """``/segment/{parameter}``: whole segments only, so matching is one comparison per segment."""
        segments = value.split("/")[1:]
        parameters = [s for s in segments if _PARAMETER.fullmatch(s)]
        if not value.startswith("/") or len(value) > _MAX_PATH_CHARS:
            raise ValueError(f"a route path starts with '/' and has at most {_MAX_PATH_CHARS} characters")
        if not all(_LITERAL.fullmatch(s) or _PARAMETER.fullmatch(s) for s in segments):
            raise ValueError("a path segment is a plain name or a {parameter}, never empty, '.', '..' or encoded")
        if len(set(parameters)) != len(parameters):
            raise ValueError("a path names each parameter once")
        return value

    @field_validator("access")
    @classmethod
    def _known_access(cls, value: str) -> str:
        if value not in (ADMIN_ACCESS, USER_ACCESS) and value not in {p.value for p in Permission}:
            raise ValueError(f"access is '{ADMIN_ACCESS}', '{USER_ACCESS}' or a permission that exists")
        return value


def is_parameter(segment: str) -> bool:
    return segment.startswith("{")


def _overlap(one: PackageRoute, other: PackageRoute) -> bool:
    """Whether one request path could match both."""
    first, second = one.path.split("/"), other.path.split("/")
    if one.method != other.method or len(first) != len(second):
        return False
    return all(a == b or is_parameter(a) or is_parameter(b) for a, b in zip(first, second))


def refuse_overlaps(routes: Sequence[PackageRoute]) -> None:
    """``ValueError`` when two of *routes* could answer one request."""
    for index, route in enumerate(routes):
        if any(_overlap(route, other) for other in routes[index + 1 :]):
            raise ValueError(f"two routes match the same requests as {route.method} {route.path}")


@dataclass(frozen=True)
class PackageRequest:
    """All a handler learns of a request."""

    method: str
    path_params: Mapping[str, str]
    query: Mapping[str, str]
    body: Any
    user_id: str
    role: str
