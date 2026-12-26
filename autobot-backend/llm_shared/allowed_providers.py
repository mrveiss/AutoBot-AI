# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which providers may be given private content in the current call (#18229).

Its own module so that candidate selection can filter with it: a disallowed external provider is not a
candidate at all, and an allowed local model further down the chain is still tried.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Iterable, Iterator, List, Optional

from llm_shared.failover_policy import is_local_provider


@dataclass
class _Scope:
    allowed: str
    refused: List[str] = field(default_factory=list)  # candidates left out of the latest selection


_SCOPE: ContextVar[Optional[_Scope]] = ContextVar("llm_allowed_external", default=None)


@contextmanager
def only_external(allowed: str) -> Iterator[None]:
    """For calls carrying private content: no external provider but *allowed*, on first try or fallback."""
    token = _SCOPE.set(_Scope(allowed))
    try:
        yield
    finally:
        _SCOPE.reset(token)


def allowed_external() -> Optional[str]:
    """The one external provider the current call may use; None when the call is not restricted."""
    scope = _SCOPE.get()
    return scope.allowed if scope else None


def is_allowed(name: str) -> bool:
    allowed = allowed_external()
    return allowed is None or name == allowed or is_local_provider(name)


def only_allowed(candidates: Iterable[str]) -> List[str]:
    """*candidates* without the providers the current call may not use, noting which were left out."""
    scope = _SCOPE.get()
    kept, refused = [], []
    for name in candidates:
        (kept if is_allowed(name) else refused).append(name)
    if scope is not None:
        scope.refused = refused
    return kept


def refused_provider() -> Optional[str]:
    """The first provider the latest selection left out, or None."""
    scope = _SCOPE.get()
    return scope.refused[0] if scope and scope.refused else None
