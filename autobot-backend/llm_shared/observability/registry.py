# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Singleton registry with fan-out to all registered LLMObserver instances (GH#6593).

All notify_* functions are awaited inline: the fan-out runs the observers with
``gather(return_exceptions=True)``, so observer exceptions are suppressed and a
failing observer never fails the request path.

An observer registered inside a package's code is that package's (#23844): it is told nothing while the package
is not running, and leaves the registry when the package is unloaded.
"""

from __future__ import annotations

import asyncio
from typing import Dict, List

from autobot_shared.plugin_attribution import (
    attribute_methods,
    record_reversal,
    require_capability,
    resolve_owner,
)
from autobot_shared.plugin_sdk.hooks import is_package_running, refresh_plugin_activity

from .base import LLMObserver

_registry: List[LLMObserver] = []
#: ``id(observer)`` to the package that registered it; the base's observers are not in it.
_owners: Dict[int, str] = {}


def register(observer: LLMObserver) -> None:
    owner = resolve_owner(None)
    require_capability("llm:call", "observe model calls")  # an observer sees prompts and answers
    _registry.append(attribute_methods(owner, observer))
    if owner:
        _owners[id(observer)] = owner
        record_reversal(owner, _remove_package_observers)


def _remove_package_observers(owner: str) -> None:
    gone = {key for key, holder in _owners.items() if holder == owner}
    _registry[:] = [o for o in _registry if id(o) not in gone]  # by identity: an equal one may be somebody else's
    for key in gone:
        del _owners[key]


async def _listening() -> List[LLMObserver]:
    """The observers to tell: the base's, and those of packages that are running."""
    if not _owners:
        return list(_registry)
    await refresh_plugin_activity()
    return [o for o in _registry if (owner := _owners.get(id(o))) is None or is_package_running(owner)]


def clear() -> None:
    """Remove all observers (test helper)."""
    _registry.clear()
    _owners.clear()


async def notify_request(request, metadata: dict) -> None:
    await asyncio.gather(
        *[o.on_request(request, metadata) for o in await _listening()],
        return_exceptions=True,
    )


async def notify_response(response, latency_ms: float, cost: float) -> None:
    await asyncio.gather(
        *[o.on_response(response, latency_ms, cost) for o in await _listening()],
        return_exceptions=True,
    )


async def notify_error(exc: Exception, request) -> None:
    await asyncio.gather(
        *[o.on_error(exc, request) for o in await _listening()],
        return_exceptions=True,
    )
