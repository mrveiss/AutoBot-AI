# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The socket-free ``autobot_shared.redis_client`` of autobot-backend's tests (#13446, #22324).

``autobot-backend/conftest.py`` decides WHEN it is in place (the four windows); this module decides what is
replaced, and there are two swaps, made and undone together:

* ``sys.modules[REDIS_CLIENT_KEY]`` becomes a stand-in whose two connection factories answer None. That
  covers every name resolved while a window is open.
* The genuine module's ``_get_connection_manager`` answers a socket-free manager. That covers every copy of
  a genuine factory taken while NO window was open (a sub-directory conftest imported during pytest's
  argument parsing, a non-backend module collected first): both factories look the manager up in their
  module globals on every call, so the copies answer None too, whatever imported them first.

A client built by calling ``RedisConnectionManager()`` directly goes through neither swap.

A test that wants a client of its own uses ``hand_out`` (#23954): an ``AsyncMock(return_value=fake)`` in place
of a factory accepts any call, so it passes on code that awaits the synchronous client.
"""

from __future__ import annotations

import functools
import importlib
import inspect
import sys
import types
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

from autobot_shared.env_utils import env_flag
from autobot_shared.live_service_probe import LIVE_TESTS_ENV
from testkit.module_stub_loaders import mark_catch_all

REDIS_CLIENT_KEY = "autobot_shared.redis_client"  # pragma: allowlist secret  -- a module name, not a credential
MANAGER_ACCESSOR = "_get_connection_manager"


def import_real_redis_client() -> types.ModuleType | None:
    """Import the genuine module once, before the first window opens.

    Importing it opens no socket — that only happens when something *calls* a factory. Having it loaded gives
    the stand-in something to delegate to, and gives each window the module the rest of the session expects
    to find rather than an empty key.

    Inside a window the key holds a stand-in (a conftest re-executed by path asks then), so answer what that
    stand-in delegates to, never the stand-in itself.
    """
    try:
        mod = importlib.import_module(REDIS_CLIENT_KEY)
    except Exception:  # bare env without the redis package — stand-in only
        return None
    return vars(mod).get("__stub_delegate__", mod)


def wants_live_redis(item: Any) -> bool:
    """True when *item* runs without the stand-in (#14932).

    Only a test marked ``integration`` or ``distributed``, which the PR unit gate deselects, and only in a run
    that opted into live services (#19479): on a machine with an install, the configured Redis is the user's.
    """
    marked = any(item.get_closest_marker(name) for name in ("integration", "distributed"))
    return marked and env_flag(LIVE_TESTS_ENV)


class _SocketFreeManager:
    """The genuine connection manager, except that it never hands out a client."""

    def __init__(self, real_accessor: Callable[[], Any]) -> None:
        self._real_accessor = real_accessor

    async def get_async_client(self, *_a: Any, **_k: Any) -> None:
        return None

    def get_sync_client(self, *_a: Any, **_k: Any) -> None:
        return None

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._real_accessor(), attr)


async def _standin_get_async_redis_client(*_a: Any, **_k: Any) -> None:
    # A coroutine returning None, so callers take their documented "Redis unavailable" branch instead of
    # awaiting a MagicMock (TypeError).
    return None


def _standin_get_redis_client(async_client: bool = False, *_a: Any, **_k: Any) -> Any:
    # None, NOT a MagicMock: config.registry._fetch_from_redis() treats any truthy client as usable and would
    # hand that MagicMock straight back as a config *value*. With async_client=True the genuine function
    # returns an awaitable, so this does too — a bare None made ``await`` raise TypeError (#22324).
    return _standin_get_async_redis_client() if async_client else None


def _fresh_factory(template: Callable[..., Any], genuine: Callable[..., Any] | None) -> Callable[..., Any]:
    """A new function answering as *template*, of the same sync or async kind, described as *genuine*.

    New on every call: ``update_wrapper`` mutates what it is given, and a shared function handed to a second
    stand-in would end up as its own ``__wrapped__``.
    """
    if inspect.iscoroutinefunction(template):

        async def factory(*args: Any, **kwargs: Any) -> Any:
            return await template(*args, **kwargs)

    else:

        def factory(*args: Any, **kwargs: Any) -> Any:
            return template(*args, **kwargs)

    return factory if genuine is None else functools.update_wrapper(factory, genuine)


def make_redis_client_standin(real: types.ModuleType | None) -> types.ModuleType:
    """Build the socket-free ``autobot_shared.redis_client`` stand-in.

    Only the two connection factories are replaced. Everything else — the ``RedisConnectionManager`` class,
    the enums, the statistics dataclasses — delegates to *real*, because backend tests do use them: e.g.
    monitoring/redis_prometheus_metrics_test.py drives the genuine ``RedisConnectionManager`` with a mocked
    metrics manager, and a MagicMock in its place turns every assertion into a tautology.

    Built once and reused by every window so ``mock.patch`` targets keep their identity across them (#13359).
    """
    mod = types.ModuleType(REDIS_CLIENT_KEY)

    def _delegate(attr: str) -> Any:
        # Dunders are answered by the module object itself or not at all — a MagicMock __path__ would make
        # the import system treat this as a package.
        if not attr.startswith("__") and real is not None:
            try:
                return getattr(real, attr)
            except AttributeError:
                pass
        if attr.startswith("__"):
            raise AttributeError(attr)
        return MagicMock()

    # Carry the genuine signature and docstring across, so introspection keeps working:
    # utils/redis_consolidation_test.py asserts get_redis_client's parameter defaults and the "CANONICAL"
    # line in its docstring. ``update_wrapper`` (in ``_fresh_factory``) also sets ``__wrapped__``, which is what makes
    # ``inspect.signature`` report the real one.
    for name, fn in (
        ("get_async_redis_client", _standin_get_async_redis_client),
        ("get_redis_client", _standin_get_redis_client),
    ):
        genuine = getattr(real, name, None) if real is not None else None
        setattr(mod, name, _fresh_factory(fn, genuine))
    mark_catch_all(mod, _delegate, delegate=real)
    return mod


def hand_out(monkeypatch: Any, client: Any, *modules: types.ModuleType) -> list[str]:
    """Make both factories hand out *client*, as strictly as the genuine ones; return the databases asked for.

    ``get_redis_client`` stays synchronous (awaiting *client* raises ``TypeError``) unless ``async_client`` is
    set, ``get_async_redis_client`` must be awaited, and both refuse an argument the genuine signature lacks.
    *modules* are those that imported a factory by name; none means ``autobot_shared.redis_client`` itself,
    which is what a function-level import reads.
    """
    real = import_real_redis_client()
    sync_signature = inspect.signature(real.get_redis_client)
    async_signature = inspect.signature(real.get_async_redis_client)
    asked: list[str] = []

    async def get_async_redis_client(*args: Any, **kwargs: Any) -> Any:
        asked.append(async_signature.bind(*args, **kwargs).arguments.get("database", "main"))
        return client

    def get_redis_client(*args: Any, **kwargs: Any) -> Any:
        given = sync_signature.bind(*args, **kwargs).arguments
        database = given.get("database", "main")
        if given.get("async_client"):
            return get_async_redis_client(database)
        asked.append(database)
        return client

    for module in modules or (importlib.import_module(REDIS_CLIENT_KEY),):
        for factory in (get_redis_client, get_async_redis_client):
            if hasattr(module, factory.__name__):
                monkeypatch.setattr(module, factory.__name__, factory)
    return asked


class ScopedRedisClient:
    """Own ``sys.modules["autobot_shared.redis_client"]`` and the genuine manager accessor for one directory.

    Re-entrant: the snapshot is taken on the outermost enter and put back when the last holder leaves, so a
    nested window (pytest_configure inside the import window) cannot restore early. Every caller installs and
    removes from the same ``try/finally``.
    """

    def __init__(self, real: types.ModuleType | None) -> None:
        self._real = real
        self._standin = make_redis_client_standin(real)
        self._holders: set[str] = set()
        self._snapshot: tuple | None = None

    def enter(self, holder: str) -> None:
        """Make both swaps if *holder* is the first to ask for them."""
        first = not self._holders
        self._holders.add(holder)
        if not first:
            return
        pkg = sys.modules.get("autobot_shared")
        accessor = None if self._real is None else getattr(self._real, MANAGER_ACCESSOR)
        self._snapshot = (
            REDIS_CLIENT_KEY in sys.modules,
            sys.modules.get(REDIS_CLIENT_KEY),
            pkg is not None and "redis_client" in pkg.__dict__,
            getattr(pkg, "redis_client", None),
            accessor,
        )
        self._bind(self._standin)
        if accessor is not None:
            manager = _SocketFreeManager(accessor)
            setattr(self._real, MANAGER_ACCESSOR, lambda: manager)

    def exit(self, holder: str) -> None:
        """Undo both swaps once the last holder is done."""
        self._holders.discard(holder)
        if not self._holders:
            self._restore()

    def restore_all(self) -> None:
        """Unconditionally undo both swaps (session-teardown safety net)."""
        self._holders.clear()
        self._restore()

    def _restore(self) -> None:
        snapshot, self._snapshot = self._snapshot, None
        if snapshot is None:
            return
        had_mod, prior_mod, had_attr, prior_attr, accessor = snapshot
        if accessor is not None:
            setattr(self._real, MANAGER_ACCESSOR, accessor)
        if had_mod:
            sys.modules[REDIS_CLIENT_KEY] = prior_mod
        else:
            sys.modules.pop(REDIS_CLIENT_KEY, None)
        pkg = sys.modules.get("autobot_shared")
        if pkg is None:
            return
        if had_attr:
            pkg.redis_client = prior_attr  # type: ignore[attr-defined]
        else:
            pkg.__dict__.pop("redis_client", None)

    @staticmethod
    def _bind(mod: types.ModuleType) -> None:
        """Install *mod* and bind it on the parent package.

        The parent bind is load-bearing: ``patch("autobot_shared.redis_client.X")`` resolves through
        ``getattr(autobot_shared, "redis_client")`` (#11661), which a bare ``sys.modules`` assignment never
        sets.
        """
        sys.modules[REDIS_CLIENT_KEY] = mod
        pkg = sys.modules.get("autobot_shared")
        if pkg is not None:
            pkg.redis_client = mod  # type: ignore[attr-defined]
