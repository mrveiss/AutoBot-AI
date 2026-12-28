# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A copy of a genuine Redis factory answers None inside a backend test (#22324).

A module imported while no stand-in window is open keeps the genuine factory for the whole session, so which
tests reached the live Redis depended on what pytest imported first. The genuine factories are taken from the
stand-in's ``__wrapped__`` — the very objects such a copy holds — so the check does not depend on any module
having been imported early. It lives under autobot-backend/ so the run window applies to it.
"""

import inspect
import sys

import pytest

_KEY = "autobot_shared.redis_client"
_FACTORIES = ("get_async_redis_client", "get_redis_client")


def _genuine_factories() -> list:
    standin = sys.modules[_KEY]
    genuine = [getattr(getattr(standin, name), "__wrapped__", None) for name in _FACTORIES]
    if None in genuine:
        pytest.skip("the stand-in has no __wrapped__ factory: the genuine module did not import (no redis package)")
    return genuine


def _holders(factories: list) -> list[tuple[str, object]]:
    """The factories themselves (never an empty population), then every module global that is one of them."""
    found = [(f"__wrapped__.{factory.__name__}", factory) for factory in factories]
    for module_name, module in list(sys.modules.items()):
        for name, value in list(getattr(module, "__dict__", {}).items()):
            found += [(f"{module_name}.{name}", factory) for factory in factories if value is factory]
    return found


def _spy_on_the_manager(monkeypatch) -> list[str]:
    """Record every client request that reaches the genuine manager class; no socket is opened."""
    from autobot_shared.redis_management.connection_manager import RedisConnectionManager

    calls: list[str] = []
    reached = object()

    async def get_async_client(*_a, **_k):
        calls.append("get_async_client")
        return reached

    def get_sync_client(*_a, **_k):
        calls.append("get_sync_client")
        return reached

    monkeypatch.setattr(RedisConnectionManager, "get_async_client", get_async_client)
    monkeypatch.setattr(RedisConnectionManager, "get_sync_client", get_sync_client)
    return calls


async def _answers(factory) -> list:
    if inspect.iscoroutinefunction(factory):
        return [await factory(database="analytics")]
    return [factory(database="main"), await factory(async_client=True, database="main")]


async def test_every_copy_of_a_genuine_factory_answers_none(monkeypatch):
    population = _holders(_genuine_factories())
    calls = _spy_on_the_manager(monkeypatch)

    offenders = []
    for where, factory in population:
        before = len(calls)
        if any(answer is not None for answer in await _answers(factory)) or len(calls) != before:
            offenders.append(where)

    print(f"genuine-factory holders checked: {len(population)}")
    assert not offenders and not calls, (
        f"{len(offenders)} of {len(population)} holders of a genuine Redis factory reached the manager "
        f"({len(calls)} calls): {offenders}"
    )
