# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Thread-safe lazy singleton factory primitives.

Issue #5423: extracted from the repeated double-checked locking pattern in
``utils/semantic_chunker*.py``.  Third-occurrence rule triggered extraction.
Issue #5632: ``async_lazy_singleton`` added for async-context singletons.
Issue #11635: every returned factory carries ``reset()`` and
``set_for_test()`` attributes (test seams, mirroring
``functools.lru_cache``'s ``cache_clear`` convention).
Issue #23426: every returned factory also carries ``peek()`` (cached instance
or ``None``, never builds) and records its last build error class, so a health
probe can report state without ever triggering a build.  ``async_lazy_singleton``
is single-flight and cancellation-safe: one loop-owned task builds the instance
and every caller shares it through ``autobot_shared.single_flight`` (#22597). It passes the arguments of the
call that starts a build to the factory, for the getters that take them (#24257).
"""

import asyncio
import functools
import importlib
import inspect
from threading import Lock
from typing import Any, Awaitable, Callable, Protocol, TypeVar, cast, overload

from autobot_shared.single_flight import (  # noqa: F401 - the closers import it here
    SHUTDOWN_SETUP_WAIT_SECONDS,
    SingleFlight,
)

T = TypeVar("T")
T_co = TypeVar("T_co", covariant=True)

_PEEK_MARKER = "_autobot_singleton_peek"


class _LastError:
    """Class name (never the message) of the last failed build, or ``None``."""

    def __init__(self) -> None:
        self.name: str | None = None

    def record(self, exc: BaseException) -> None:
        self.name = type(exc).__name__

    def clear(self) -> None:
        self.name = None


def _mark_peek(read: Callable[[], Any], errors: _LastError) -> Callable[[], Any]:
    """Tag ``read`` as a non-building peek and attach ``last_error()``."""
    setattr(read, _PEEK_MARKER, True)
    read.last_error = lambda: errors.name  # type: ignore[attr-defined]
    return read


def is_peek(candidate: Any) -> bool:
    """True when ``candidate`` is a marked, non-building peek callable."""
    return getattr(candidate, _PEEK_MARKER, False) is True


def peek_last_error(peek: Callable[[], Any]) -> str | None:
    """Last recorded build-error class name for ``peek``, or ``None``."""
    reader = getattr(peek, "last_error", None)
    return reader() if callable(reader) else None


def peek_module_slot(module_name: str, attr: str) -> Callable[[], Any]:
    """Peek a module-level slot of a hand-rolled getter without building it.

    Raises ``AttributeError`` when the slot does not exist, so a renamed slot
    surfaces as a failing probe (``down``) rather than a silent ``idle``.
    """

    def _peek() -> Any:
        module = importlib.import_module(module_name)
        if not hasattr(module, attr):
            raise AttributeError(f"{module_name} has no module-level slot {attr!r}")
        return getattr(module, attr)

    return _mark_peek(_peek, _LastError())


def _recording(factory: Callable[..., Any], errors: _LastError) -> Callable[..., Any]:
    """Wrap a sync factory so a failure is recorded (and re-raised) and success clears it."""

    def _build(*args: Any, **kwargs: Any) -> Any:
        try:
            value = factory(*args, **kwargs)
        except Exception as exc:
            errors.record(exc)
            raise
        errors.clear()
        return value

    return _build


class _SyncSlot:
    """Thread-safe cached slot behind the sync factories: value, lock, last build error, first-args guard.

    ``unset`` is the "not built yet" marker: ``None`` for ``lazy_singleton``, a private sentinel for
    ``lazy_optional_singleton`` (where ``None`` is a legitimate cached value).
    """

    def __init__(self, factory: Callable[..., Any], unset: Any) -> None:
        self.unset = unset
        self.value: Any = unset
        self.lock = Lock()
        self.errors = _LastError()
        self.first: tuple | None = None  # (args, kwargs) of the call that built the value
        self._build = _recording(factory, self.errors)

    def get(self, *args: Any, **kwargs: Any) -> Any:
        # Read into a local: reset() can flip ``value`` back to unset after the unlocked
        # check, and callers must never observe that transition (or the sentinel).
        result = self.value
        if result is not self.unset:
            if args or kwargs:
                self._check_args(args, kwargs)
            return result
        with self.lock:
            if self.value is self.unset:
                self.value = self._build(*args, **kwargs)
                self.first = (args, dict(kwargs))
            return self.value

    def _check_args(self, args: tuple, kwargs: dict) -> None:
        with self.lock:  # guard state is mutated by reset(); snapshot under lock
            first_args, first_kwargs = self.first or (None, None)
        if args != first_args or kwargs != first_kwargs:
            raise RuntimeError(
                f"lazy_singleton: called with different args after first construction. "
                f"First: args={first_args!r}, kwargs={first_kwargs!r}. "
                f"Now: args={args!r}, kwargs={kwargs!r}."
            )

    def peek(self) -> Any:
        result = self.value
        return None if result is self.unset else result

    def reset(self) -> None:
        with self.lock:
            self.value = self.unset
            self.first = None
            self.errors.clear()

    def set_for_test(self, value: Any) -> None:
        with self.lock:
            self.value = value
            self.first = ((), {})


def _attach(get: Callable[..., Any], slot: _SyncSlot) -> Callable[..., Any]:
    """Give ``get`` the test seams and the non-building ``peek`` every sync factory carries."""
    get.reset = slot.reset  # type: ignore[attr-defined]
    get.set_for_test = slot.set_for_test  # type: ignore[attr-defined]
    # A bound method takes no attributes, so the marked peek is a plain function over the slot.
    get.peek = _mark_peek(lambda: slot.peek(), slot.errors)  # type: ignore[attr-defined]
    return get


def lazy_optional_singleton(factory: Callable[[], T | None]) -> Callable[[], T | None]:
    """Return a factory that creates and caches a thread-safe optional singleton.

    Like ``lazy_singleton`` but supports ``None`` as a valid cached value.
    Uses a sentinel ``_UNSET`` object to distinguish "not yet initialised"
    from "initialised to None" (e.g. when construction fails gracefully).

    Issue #5576: used for ``get_secure_sandbox()`` which returns None on
    Docker initialisation failure.

    The returned factory exposes ``reset()`` (clear the cached value so the
    next call re-invokes the factory) and ``set_for_test(value)`` (inject a
    replacement, including ``None``). Test seams only — production code must
    not call them.
    """
    slot = _SyncSlot(factory, object())

    def _get() -> T | None:
        return slot.get()

    return _attach(_get, slot)


def lazy_singleton(factory: Callable[..., T]) -> Callable[..., T]:
    """Return a factory that creates and caches a thread-safe singleton.

    Uses double-checked locking so the common (already-initialised) path
    never acquires the lock.

    Raises RuntimeError if called again with different args than the first
    call, to prevent silent mis-configuration.

    The returned factory exposes ``reset()`` (clear the cached instance and
    first-args guard so the next call re-constructs) and
    ``set_for_test(instance)`` (inject a test double; after injection, call
    the factory with no args). Test seams only — production code must not
    call them.
    """
    slot = _SyncSlot(factory, None)

    def get(*args, **kwargs) -> T:
        return slot.get(*args, **kwargs)

    return _attach(get, slot)


class _AsyncSlot:
    """The cached instance and the ONE loop-owned build task behind ``async_lazy_singleton`` (#23426)."""

    def __init__(self, factory: Callable[..., Any], errors: _LastError) -> None:
        self.instance: Any = None
        self._flight: SingleFlight[None, Any] = SingleFlight()
        self._factory = factory
        self._name = getattr(factory, "__qualname__", type(factory).__name__)
        self._errors = errors

    async def _build(self, args: tuple, kwargs: dict) -> Any:
        me = asyncio.current_task()
        try:
            factory = self._factory
            is_coroutine = inspect.iscoroutinefunction(factory)
            value = await factory(*args, **kwargs) if is_coroutine else factory(*args, **kwargs)
        except Exception as exc:
            if self._flight.current(None) is me:  # a build dropped by reset()/set_for_test() records nothing
                self._errors.record(exc)
            raise
        if self._flight.current(None) is me:  # a build dropped by reset()/set_for_test() must not repopulate
            self.instance = value
            self._errors.clear()
        return value

    async def get(self, args: tuple, kwargs: dict) -> Any:
        if self.instance is not None:
            return self.instance
        return await self._flight.run(None, functools.partial(self._build, args, kwargs))

    async def drain(self, timeout: float | None = None) -> bool:
        """Wait until no build is under way, at most *timeout* seconds; what a build published stays."""
        return await self._flight.drain(timeout, self._name)

    async def reload(self) -> Any:
        """A fresh instance. The builds under way end first, so two never run at once."""
        if pending := self._flight.unfinished():
            await asyncio.wait(pending)
        self.instance = None  # no await up to the join: reloads that waited together share one build
        return await self.get((), {})

    def drop(self, instance: Any = None) -> None:
        """Forget any in-flight build and set the cached instance (``None`` clears it)."""
        self.instance = instance
        self._flight.forget(None)


class AsyncSingleton(Protocol[T_co]):
    """What ``async_lazy_singleton`` returns: the getter and its seams."""

    async def __call__(self, *args: Any, **kwargs: Any) -> T_co: ...

    def peek(self) -> T_co | None: ...

    async def reset(self) -> None: ...

    async def drain(self, timeout: float | None = None) -> bool: ...

    async def reload(self) -> T_co: ...

    def set_for_test(self, instance: Any) -> None: ...


@overload
def async_lazy_singleton(factory: Callable[..., Awaitable[T]]) -> AsyncSingleton[T]: ...


@overload
def async_lazy_singleton(factory: Callable[..., T]) -> AsyncSingleton[T]: ...


def async_lazy_singleton(factory: Callable[..., Any]) -> AsyncSingleton[Any]:
    """Return an async factory that creates and caches a single-flight lazy singleton (#5632, #23426).

    The factory may be sync or ``async def``. The first ``await get()`` starts ONE loop-owned task that every
    caller shares (``SingleFlight``), so a cancelled waiter (e.g. a health-probe timeout) leaves the
    build running instead of letting the next caller start another. A caller gets the instance only once the
    factory has returned; a failed build keeps nothing, so the next call retries (#19156, #24257), and its
    error class is recorded (``get.peek.last_error()``).

    Arguments of ``get()`` go to the factory of the build that call starts; once an instance exists they are
    ignored. A factory function's parameters are the getter's signature.

    To close or shut down, ``await get.drain(SHUTDOWN_SETUP_WAIT_SECONDS)``, then act on ``get.peek()``: a build
    under way would otherwise publish after the close. In production, ``await get.reload()`` replaces the instance.

    Exposes ``peek()`` (cached instance or ``None``; never builds), ``await reset()`` (a coroutine: MUST be
    awaited; drops the instance and any in-flight build) and ``set_for_test(instance)``. Test seams only.
    """
    errors = _LastError()
    flight = _AsyncSlot(factory, errors)

    async def get(*args: Any, **kwargs: Any) -> Any:
        return await flight.get(args, kwargs)

    async def _reset() -> None:
        flight.drop()
        errors.clear()

    # FastAPI reads the signature of a dependency: never show it ``*args``.
    signature = inspect.signature(factory) if inspect.isfunction(factory) else inspect.Signature()
    get.__signature__ = signature  # type: ignore[attr-defined]
    get.reset = _reset  # type: ignore[attr-defined]
    get.set_for_test = flight.drop  # type: ignore[attr-defined]
    get.drain = flight.drain  # type: ignore[attr-defined]
    get.reload = flight.reload  # type: ignore[attr-defined]
    get.peek = _mark_peek(lambda: flight.instance, errors)  # type: ignore[attr-defined]
    return cast("AsyncSingleton[Any]", get)
