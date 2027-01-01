# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who is calling a skill, for one that reads what only that person may read (#14483).

The execute route says it; a skill never takes it from its parameters, which the caller writes. Without it
such a skill refuses, so an event emitter has to say whose file it hands over.
"""

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SkillCaller:
    """The authenticated request and its user."""

    request: Any
    user: dict


_CALLER: ContextVar[SkillCaller | None] = ContextVar("skill_caller", default=None)


@contextlib.contextmanager
def calling_as(request: Any, user: dict) -> Iterator[None]:
    """Run the enclosed skill call for *user*."""
    token = _CALLER.set(SkillCaller(request, user))
    try:
        yield
    finally:
        _CALLER.reset(token)


def current_skill_caller() -> SkillCaller | None:
    """The person the running skill call is for; None when nobody said."""
    return _CALLER.get()
