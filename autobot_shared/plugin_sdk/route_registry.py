# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The HTTP routes packages have registered in this process, and the running of their handlers (#18015).

The base mounts none of them: one dispatcher asks :meth:`RouteRegistry.find` for each request. A handler runs
as its package, under a concurrency cap and a time limit. A package that is unloaded takes no new request; the
running ones are waited for, then cancelled.

The time limit and the cancelling act where a handler awaits; code that blocks the event loop is not interrupted.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from autobot_shared.env_utils import env_float_clamped, env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.plugin_attribution import (
    attributed,
    record_reversal,
    registering_for_plugin,
    require_capability,
    resolve_owner,
)

from .base import PluginRegistry
from .capabilities import CapabilityChecker, PluginCapability
from .contracts import takes
from .hooks import is_package_running
from .route_contract import PackageRequest, PackageRoute, is_parameter

logger = get_logger(__name__)

CONCURRENCY_PER_PACKAGE = env_int_clamped("AUTOBOT_PACKAGE_ROUTE_CONCURRENCY", 8, min_v=1, max_v=256)
HANDLER_TIMEOUT_S = env_float_clamped("AUTOBOT_PACKAGE_ROUTE_TIMEOUT_S", 30.0, min_v=0.1, max_v=600.0)
DRAIN_TIMEOUT_S = env_float_clamped("AUTOBOT_PACKAGE_ROUTE_DRAIN_S", 10.0, min_v=0.0, max_v=300.0)

Handler = Callable[[PackageRequest], Awaitable[Any]]


class RouteBusy(RuntimeError):
    """The package already runs as many requests as it may."""


class RouteTimeout(RuntimeError):
    """The handler did not answer in time."""


class RouteGone(RuntimeError):
    """The route was unloaded, or its package stopped running, before the handler answered."""


@dataclass(frozen=True)
class RegisteredRoute:
    """A declared route with its handler."""

    route: PackageRoute
    handler: Handler

    def parameters(self, segments: Sequence[str]) -> dict[str, str] | None:
        """The path parameters when *segments* match, else None; one comparison per segment."""
        pattern = self.route.path.split("/")[1:]
        if len(pattern) != len(segments):
            return None
        if not all(is_parameter(p) or p == s for p, s in zip(pattern, segments)):
            return None
        return {p[1:-1]: s for p, s in zip(pattern, segments) if is_parameter(p)}


class RouteRegistry:
    """Process-wide, like the hook and tool registries."""

    _instance: RouteRegistry | None = None

    def __new__(cls) -> RouteRegistry:
        if cls._instance is None:
            cls._routes: dict[str, dict[tuple[str, str], RegisteredRoute]] = {}
            cls._running: dict[str, set[asyncio.Task]] = {}
            cls._closing: set[str] = set()
            cls._instance = super().__new__(cls)
        return cls._instance

    def register(self, method: str, path: str, handler: Handler, plugin_name: str | None = None) -> None:
        """Fill one route of the manifest of *plugin_name*, from ``initialize()``.

        Raises:
            PermissionError: the package is not granted ``network:inbound``, or names another package.
            ValueError: the manifest declares no such route, the handler is not fit, or it is filled already.
        """
        owner = resolve_owner(plugin_name)
        plugin = PluginRegistry().get_plugin(owner) if owner else None
        if owner is None or plugin is None:
            raise ValueError("a route belongs to a package that is being loaded")
        require_capability("network:inbound", f"register the route {method} {path}", owner)
        declared = next((r for r in plugin.manifest.routes if (r.method, r.path) == (method, path)), None)
        if declared is None:
            raise ValueError(f"the manifest of {owner} declares no route {method} {path}")
        if why := handler_refusal(handler):
            raise ValueError(f"the handler of {method} {path} {why}")
        routes = self._routes.setdefault(owner, {})
        if (method, path) in routes:
            raise ValueError(f"the route {method} {path} of {owner} has a handler already")
        routes[(method, path)] = RegisteredRoute(declared, attributed(owner, handler))
        self._closing.discard(owner)
        record_reversal(owner, self.unregister_plugin)

    def routes(self, plugin_name: str) -> list[RegisteredRoute]:
        return list(self._routes.get(plugin_name, {}).values())

    def find(self, plugin_name: str, method: str, segments: Sequence[str]) -> tuple[RegisteredRoute, dict] | None:
        """The route that answers and its path parameters; None when there is none the package may serve."""
        if plugin_name in self._closing:
            return None
        for entry in self.routes(plugin_name):
            if entry.route.method == method and (parameters := entry.parameters(segments)) is not None:
                operation = f"serve {method} {entry.route.path}"
                granted = CapabilityChecker().permits(plugin_name, PluginCapability.NETWORK_INBOUND, operation)
                return (entry, parameters) if granted else None
        return None

    def _holds(self, plugin_name: str, entry: RegisteredRoute) -> bool:
        """Whether *entry* is still the registered route: not after an unload, nor after the load that follows."""
        held = self._routes.get(plugin_name, {}).get((entry.route.method, entry.route.path))
        return held is entry and plugin_name not in self._closing

    def _start(self, plugin_name: str, entry: RegisteredRoute, request: PackageRequest) -> asyncio.Task:
        """Check and start in one step: it is not a coroutine, so nothing can end the package in between."""
        running = self._running.setdefault(plugin_name, set())
        if not (self._holds(plugin_name, entry) and is_package_running(plugin_name)):
            raise RouteGone(plugin_name)
        if len(running) >= CONCURRENCY_PER_PACKAGE:
            raise RouteBusy(plugin_name)
        with registering_for_plugin(plugin_name):  # the task copies the context: what it does is the package's
            task = asyncio.create_task(_outcome(entry.handler, request))
        running.add(task)
        task.add_done_callback(running.discard)
        return task

    async def call(self, plugin_name: str, entry: RegisteredRoute, request: PackageRequest) -> tuple[bool, Any]:
        """``(True, what the handler of *entry* returned)``, or ``(False, the error it raised)``.

        Raises:
            RouteBusy, RouteTimeout, RouteGone.
        """
        task = self._start(plugin_name, entry, request)
        try:
            done, _ = await asyncio.wait({task}, timeout=HANDLER_TIMEOUT_S)
        finally:
            if not task.done():
                task.cancel()  # out of time, or the caller went away
        if not done:
            raise RouteTimeout(plugin_name)
        if not task.cancelled():
            return task.result()
        if not self._holds(plugin_name, entry):
            raise RouteGone(plugin_name)
        return False, asyncio.CancelledError()  # the handler's own: a failure like any other

    async def drain(self, plugin_name: str) -> None:
        """Refuse new requests of *plugin_name*, wait for the running ones up to the limit, then cancel them."""
        self._closing.add(plugin_name)
        running = set(self._running.get(plugin_name, ()))
        if not running:
            return
        _, late = await asyncio.wait(running, timeout=DRAIN_TIMEOUT_S)
        for task in late:
            task.cancel()
        if late:
            logger.warning("Package %s: cancelled %d request(s) still running at unload", plugin_name, len(late))
            await asyncio.wait(late, timeout=DRAIN_TIMEOUT_S)

    def reopen(self, plugin_name: str) -> None:
        """Take requests again after a :meth:`drain` whose unload did not follow."""
        self._closing.discard(plugin_name)

    def unregister_plugin(self, plugin_name: str) -> None:
        self._routes.pop(plugin_name, None)
        self._closing.discard(plugin_name)

    def clear(self) -> None:
        """Forget every route and count (for testing)."""
        self._routes.clear()
        self._running.clear()
        self._closing.clear()


def handler_refusal(handler: Any) -> str | None:
    """Why *handler* cannot answer a route, or None."""
    return takes(handler, 1)


async def _outcome(handler: Handler, request: PackageRequest) -> tuple[bool, Any]:
    """Whatever a package raises stays in its task and is handed back as a value."""
    try:
        return True, await handler(request)
    except asyncio.CancelledError:
        raise
    except BaseException as error:  # noqa: BLE001 -- SystemExit from a task would stop the loop
        return False, error


def route_refusal(value: Any) -> str | None:
    """The ``http.routes`` contract: ``(method, path, handler)``."""
    if not (isinstance(value, tuple) and len(value) == 3):
        return "is not a (method, path, handler) triple"
    method, path, handler = value
    try:
        PackageRoute(method=method, path=path)
    except ValueError:
        return "has a method or a path that no route may have"
    return handler_refusal(handler)
