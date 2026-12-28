# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a connection point asks of whatever fills it (#23844).

A contract has a version, one registry, what happens when nothing fills it, and a check any implementation can
be run through. There is no unfilled behaviour that allows: the base refuses, or does without the feature.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from .base import version_refusal

FIRST_VERSION = "1.0"

#: Why an implementation does not meet a contract, or None when it does.
Check = Callable[[Any], "str | None"]


class Unfilled(str, Enum):
    """What the base does when nothing fills a point."""

    REFUSE = "refuse"
    EMPTY = "empty"


@dataclass(frozen=True)
class Contract:
    """One connection point. *registry* is ``<module>:<class>`` of the store that holds what fills it.

    With *many*, several packages may declare the point, each naming what it ``holds``, and code may register too.
    """

    point: str
    registry: str
    unfilled: Unfilled
    check: Check
    version: str = FIRST_VERSION
    note: str = ""
    many: bool = False

    def refusal(self, wanted: str) -> str | None:
        """Why a package written for version *wanted* of this point cannot fill it."""
        return version_refusal(wanted, self.version, f"{self.point} contract")


def text(value: Any) -> str | None:
    return None if isinstance(value, str) and value.strip() else "is not a non-empty string"


def mapping_of_schemas(value: Any) -> str | None:
    if isinstance(value, dict) and all(isinstance(k, str) and isinstance(v, dict) for k, v in value.items()):
        return None
    return "is not a mapping of name to schema"


def exception_type(value: Any) -> str | None:
    return None if isinstance(value, type) and issubclass(value, Exception) else "is not an exception class"


def takes(value: Any, arguments: int, *, coroutine: bool = True) -> str | None:
    """Whether *value* can be called with *arguments* positional arguments, and is async when it must be."""
    if not callable(value):
        return "is not callable"
    if coroutine and not inspect.iscoroutinefunction(value):
        return "is not an async function"
    try:
        inspect.signature(value).bind(*[None] * arguments)
    except TypeError:
        return f"does not take {arguments} positional argument(s)"
    return None


def function(arguments: int, *, coroutine: bool = True) -> Check:
    return lambda value: takes(value, arguments, coroutine=coroutine)


def class_with(method: str) -> Check:
    """A class whose instances answer the async *method*."""

    def check(value: Any) -> str | None:
        if not isinstance(value, type):
            return "is not a class"
        if not inspect.iscoroutinefunction(getattr(value, method, None)):
            return f"has no async method {method}()"
        return None

    return check


def members(*, coroutines: tuple[str, ...] = (), methods: tuple[str, ...] = ()) -> Check:
    """An object with the named async and plain methods."""

    def check(value: Any) -> str | None:
        for name in coroutines:
            if not inspect.iscoroutinefunction(getattr(value, name, None)):
                return f"has no async method {name}()"
        for name in methods:
            if not callable(getattr(value, name, None)):
                return f"has no method {name}()"
        return None

    return check
