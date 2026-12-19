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
and every caller awaits it through ``asyncio.shield``.
"""

import asyncio
import importlib
import inspect
from threading import Lock
from typing import Any, Awaitable, Callable, TypeVar

T = TypeVar("T")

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
    _lock = Lock()
    _UNSET: Any = object()
    _instance: Any = _UNSET
    _errors = _LastError()
    _build = _recording(factory, _errors)

    def _get() -> T | None:
        nonlocal _instance
        # Read into a local: reset() can flip _instance back to _UNSET after
        # the unlocked check, and the sentinel must never leak to callers.
        result = _instance
        if result is _UNSET:
            with _lock:
                if _instance is _UNSET:
                    _instance = _build()
                result = _instance
        return result  # type: ignore[return-value]

    def _reset() -> None:
        nonlocal _instance
        with _lock:
            _instance = _UNSET
            _errors.clear()

    def _set_for_test(value: T | None) -> None:
        nonlocal _instance
        with _lock:
            _instance = value

    def _peek() -> T | None:
        result = _instance
        return None if result is _UNSET else result

    _get.reset = _reset  # type: ignore[attr-defined]
    _get.set_for_test = _set_for_test  # type: ignore[attr-defined]
    _get.peek = _mark_peek(_peek, _errors)  # type: ignore[attr-defined]
    return _get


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
    instance: T | None = None
    lock = Lock()
    _first_args: tuple | None = None
    _first_kwargs: dict | None = None
    errors = _LastError()
    build = _recording(factory, errors)

    def get(*args, **kwargs) -> T:
        nonlocal instance, _first_args, _first_kwargs
        # Read into a local: reset() can flip instance back to None after the
        # unlocked check, and callers must never observe that transition.
        result = instance
        if result is None:
            with lock:
                if instance is None:
                    instance = build(*args, **kwargs)
                    _first_args = args
                    _first_kwargs = dict(kwargs)
                result = instance
        elif args or kwargs:
            with lock:  # guard state is mutated by reset(); snapshot under lock
                first_args = _first_args
                first_kwargs = _first_kwargs
            if args != first_args or kwargs != first_kwargs:
                raise RuntimeError(
                    f"lazy_singleton: called with different args after first construction. "
                    f"First: args={first_args!r}, kwargs={first_kwargs!r}. "
                    f"Now: args={args!r}, kwargs={kwargs!r}."
                )
        return result

    def _reset() -> None:
        nonlocal instance, _first_args, _first_kwargs
        with lock:
            instance = None
            _first_args = None
            _first_kwargs = None
            errors.clear()

    def _set_for_test(value: T) -> None:
        nonlocal instance, _first_args, _first_kwargs
        with lock:
            instance = value
            _first_args = ()
            _first_kwargs = {}

    get.reset = _reset  # type: ignore[attr-defined]
    get.set_for_test = _set_for_test  # type: ignore[attr-defined]
    get.peek = _mark_peek(lambda: instance, errors)  # type: ignore[attr-defined]
    return get


class _SingleFlight:
    """The cached instance and the ONE loop-owned build task behind ``async_lazy_singleton`` (#23426)."""

    def __init__(self, factory: Callable[..., Any], errors: _LastError) -> None:
        self.instance: Any = None
        self._task: asyncio.Task | None = None
        self._factory = factory
        self._errors = errors

    async def _build(self) -> Any:
        me = asyncio.current_task()
        try:
            factory = self._factory
            value = await factory() if inspect.iscoroutinefunction(factory) else factory()
        except Exception as exc:
            self._errors.record(exc)
            if self._task is me:
                self._task = None
            raise
        if self._task is me:  # a build dropped by reset()/set_for_test() must not repopulate the cache
            self.instance = value
            self._errors.clear()
        return value

    async def get(self) -> Any:
        if self.instance is not None:
            return self.instance
        loop = asyncio.get_running_loop()
        task = self._task
        if task is None or task.done() or task.get_loop() is not loop:
            task = self._task = loop.create_task(self._build())
            # A build whose every waiter was cancelled must not log "never retrieved".
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
        return await asyncio.shield(task)

    def drop(self, instance: Any = None) -> None:
        """Forget any in-flight build and set the cached instance (``None`` clears it)."""
        self.instance = instance
        self._task = None


def async_lazy_singleton(factory: Callable[..., Any]) -> Callable[[], Awaitable[T]]:
    """Return an async factory that creates and caches a single-flight lazy singleton.

    The factory may be a plain callable (sync) or a coroutine function (async def).
    Construction runs exactly once: the first ``await get()`` starts ONE
    loop-owned task for the factory and every caller awaits that same task
    through ``asyncio.shield``, so a cancelled waiter (e.g. a health-probe
    timeout) leaves the build running instead of abandoning it and letting the
    next caller start another (#23426).  A failed build is cleared so the next
    call retries (#19156) and its error class is recorded (``get.peek.last_error()``).

    Issue #5632: extracted from ~7 repeated async double-checked locking patterns.

    The returned factory exposes ``peek()`` (cached instance or ``None``;
    never builds), ``await reset()`` (clear the cached instance and drop any
    in-flight build — it is a coroutine and MUST be awaited; a bare
    ``get.reset()`` is a silent no-op) and ``set_for_test(instance)``
    (synchronous injection of a test double). Test seams only — production
    code must not call ``reset``/``set_for_test``.
    """
    errors = _LastError()
    flight = _SingleFlight(factory, errors)

    async def get() -> T:
        return await flight.get()

    async def _reset() -> None:
        flight.drop()
        errors.clear()

    get.reset = _reset  # type: ignore[attr-defined]
    get.set_for_test = flight.drop  # type: ignore[attr-defined]
    get.peek = _mark_peek(lambda: flight.instance, errors)  # type: ignore[attr-defined]
    return get
