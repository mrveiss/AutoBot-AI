# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which plugin's code is registering hooks and tools right now (#19302).

The plugin host sets this around ``initialize()``. Hook and tool registries read it so a registration made
inside plugin code is recorded against that plugin, and a plugin cannot register under another's name.

Limit: this is cooperative attribution. A registration made outside the context (from a thread executor,
or a callback that runs later) carries no owner. Plugins run in-process and are trusted code (see
``docs/developer/THREAT_MODEL.md``); this makes honest mistakes visible, it is not a sandbox.
"""

import functools
import importlib
import inspect
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from typing import Any, Callable, Iterator, TypeVar

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)
_T = TypeVar("_T")
_Scope = Callable[[], AbstractContextManager[None]]
#: Set by :func:`attributed` on its wrapper, holding that wrapper: ``functools.wraps`` copies it to a later
#: decorator, which is then not taken for one.
_ATTRIBUTED = "_autobot_attributed"

_registering_plugin: ContextVar[str | None] = ContextVar("registering_plugin", default=None)


@contextmanager
def registering_for_plugin(plugin_name: str) -> Iterator[None]:
    """Attribute every hook and tool registered inside the block to *plugin_name*."""
    token = _registering_plugin.set(plugin_name)
    try:
        yield
    finally:
        _registering_plugin.reset(token)


@contextmanager
def registering_for_host() -> Iterator[None]:
    """Attribute the block to the base, even when a plugin's code is what reached it (#23844)."""
    token = _registering_plugin.set(None)
    try:
        yield
    finally:
        _registering_plugin.reset(token)


#: What to undo for a plugin when the host unloads it, for stores this package cannot import (#23844).
Undo = Callable[[str], None]
_reversals: dict[str, set[Undo]] = {}


def record_reversal(plugin_name: str, undo: Undo) -> None:
    """Have ``undo(plugin_name)`` run when the host removes what *plugin_name* registered."""
    _reversals.setdefault(plugin_name, set()).add(undo)


def reverse_recorded(plugin_name: str) -> list[Exception]:
    """Run and forget what was recorded for *plugin_name*, as the base; the errors of those that failed.

    Run as the host, so whichever plugin's code asked for the removal, an owner check cannot refuse it. One
    failure does not stop the others.
    """
    failures: list[Exception] = []
    with registering_for_host():
        for undo in _reversals.pop(plugin_name, set()):
            try:
                undo(plugin_name)
            except Exception as exc:  # noqa: BLE001 -- returned to the host, which logs it
                failures.append(exc)
    return failures


#: ``(package, capability value, operation)``; raises when the package is not granted it (#17459).
CapabilityGate = Callable[[str, str, str], None]
_capability_gate: CapabilityGate | None = None


def set_capability_gate(gate: CapabilityGate) -> None:
    global _capability_gate  # noqa: PLW0603 -- the plugin SDK installs the one checker
    _capability_gate = gate


def _load_checker() -> None:
    """Import the plugin SDK's checker, which installs the gate; a registration can come before it is loaded."""
    try:
        importlib.import_module("autobot_shared.plugin_sdk.capabilities")
    except Exception as exc:  # noqa: BLE001 -- with no gate the caller is refused
        logger.error("The capability checker cannot be loaded: %s", type(exc).__name__)


def require_capability(capability: str, operation: str, owner: str | None = None) -> None:
    """Refuse *operation* when a package's code asks and it is not granted *capability*; the base always may.

    *owner* defaults to the package whose code is running. This checks a promise; it is not a sandbox.

    Raises:
        PermissionError: not granted, or nothing is there to tell.
    """
    name = owner or current_plugin()
    if name is None:
        return
    if _capability_gate is None:
        _load_checker()
    if _capability_gate is None:
        raise PermissionError(f"plugin '{name}' cannot {operation}: no capability checker is installed")
    _capability_gate(name, capability, operation)


def scope_for(plugin_name: str | None) -> AbstractContextManager[None]:
    """Attribute the block to *plugin_name*; a no-op for a host callback with no plugin."""
    return registering_for_plugin(plugin_name) if plugin_name else nullcontext()


def current_plugin() -> str | None:
    """The plugin whose code is running the registration, or None outside plugin context."""
    return _registering_plugin.get()


def resolve_owner(claimed: str | None) -> str | None:
    """The owner to record: *claimed* outside plugin context; inside it the plugin itself.

    Raises:
        PermissionError: inside plugin context, *claimed* names a different plugin.
    """
    current = current_plugin()
    if current is None or claimed in (None, current):
        return current or claimed
    raise PermissionError(f"plugin '{current}' cannot register under the name '{claimed}'")


async def _awaited(scope: _Scope, awaitable: Any) -> Any:
    with scope():
        return await awaitable


async def _streamed(scope: _Scope, stream: Any) -> Any:
    """*stream* with each step taken inside *scope*, which is never held across a yield to the consumer."""
    try:
        while True:
            with scope():
                try:
                    item = await anext(stream)
                except StopAsyncIteration:
                    return
            yield item
    finally:
        with scope():
            await stream.aclose()


def _in_scope(scope: _Scope, call: Callable[..., Any], before: Callable[[], None] = lambda: None) -> Any:
    """*call*, run inside *scope* whether it is plain, a coroutine or an async generator; *before* runs outside."""
    if inspect.iscoroutinefunction(call):

        async def run_async(*args: Any, **kwargs: Any) -> Any:
            before()
            with scope():
                return await call(*args, **kwargs)

        return functools.wraps(call)(run_async)

    def run(*args: Any, **kwargs: Any) -> Any:
        before()
        with scope():
            result = call(*args, **kwargs)
        if inspect.iscoroutine(result):
            return _awaited(scope, result)
        return _streamed(scope, result) if inspect.isasyncgen(result) else result

    return functools.wraps(call)(_still_a_stream(run) if inspect.isasyncgenfunction(call) else run)


def _still_a_stream(run: Callable[..., Any]) -> Callable[..., Any]:
    """*run* as an async generator function again, for a caller that asks what it holds."""

    async def stream(*args: Any, **kwargs: Any) -> Any:
        inner = run(*args, **kwargs)
        try:
            async for item in inner:
                yield item
        finally:
            await inner.aclose()

    return stream


def attributed(owner: str | None, call: _T) -> _T:
    """A callable the base stores for package *owner*, to run as that package; the base's own is unchanged."""
    if owner is None or not callable(call):
        return call
    wrapper: _T = _in_scope(functools.partial(registering_for_plugin, owner), call)
    setattr(wrapper, _ATTRIBUTED, wrapper)
    return wrapper


def attribute_methods(owner: str | None, obj: _T) -> _T:
    """:func:`attributed` over every public method of an object the base stores for package *owner*, in place."""
    if owner is None:
        return obj
    for name in dir(type(obj)):
        if name.startswith("_") or not inspect.isfunction(inspect.getattr_static(type(obj), name)):
            continue
        method = getattr(obj, name)
        if getattr(method, _ATTRIBUTED, None) is not method:
            setattr(obj, name, attributed(owner, method))
    return obj


def base_service(capability: str, *methods: str) -> Callable[[type[_T]], type[_T]]:
    """Class decorator for a base service a package may call: *methods* need *capability* and run as the base.

    What the service then does, and any task it starts, is not refused to or remembered as the package's.
    """

    def decorate(cls: type[_T]) -> type[_T]:
        for name in methods:
            check = functools.partial(require_capability, capability, f"call {cls.__name__}.{name}")
            setattr(cls, name, _in_scope(registering_for_host, getattr(cls, name), check))
        return cls

    return decorate
