# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What ``config.config_manager`` is while the manager is being built (#1862, #23781).

A module that imports the name then keeps the stand-in, so it forwards every read and write to the
manager once one exists. Before that, the reads in ``_ANSWERS`` get defaults; its writers (``set``,
``set_nested``, ``save_config_async``, ``set_config_value_async``) and attribute assignment or deletion
raise ``ConfigNotReadyError``; any other name raises ``AttributeError``. Nothing here logs: this runs
while a logger may be being built.
"""

import functools
import inspect
import sys
import threading
from contextlib import contextmanager
from copy import deepcopy
from typing import Any, Callable, Iterator

from autobot_shared.ssot_config import config as _ssot_config

# True once a logger may have been built from a default here; repair_loggers_if_due() rebuilds it.
defaults_used_for_logging = False
_builder_thread: "int | None" = None  # the thread building the manager; it holds the singleton lock


class ConfigNotReadyError(RuntimeError):
    """A write reached the config manager before one was built, so it could not be kept (#23781)."""


def _real_manager() -> Any:
    """The built manager, or None. Never builds one and never waits for a lock."""
    package = sys.modules.get(__package__ or "config")
    cached = getattr(package, "_lazy_cache", {}).get("config_manager")
    # A direct get_config_manager() build does not fill the package cache.
    getter = getattr(sys.modules.get("config.manager"), "get_config_manager", None)
    peek = getattr(getter, "peek", None)
    for found in (cached, peek() if peek else None):
        # Never a stand-in: forwarding to one would recurse.
        if found is not None and type(found) is not _ConfigStub:
            return found
    return None


@contextmanager
def recording_builder() -> Iterator[None]:
    """Remember which thread is building, so ``guard_reentry`` does not let it wait for itself."""
    global _builder_thread
    previous, _builder_thread = _builder_thread, threading.get_ident()
    try:
        yield
    finally:
        _builder_thread = previous


def guard_reentry(get: Callable[..., Any]) -> Callable[..., Any]:
    """``get_config_manager`` that answers the building thread with a stand-in (#23781).

    The singleton's lock is not re-entrant, so that thread would wait for itself. The stand-in cannot
    honour arguments, so a re-entrant call with any raises ``RuntimeError``.
    """

    @functools.wraps(get)  # carries reset, set_for_test and peek
    def guarded(*args: Any, **kwargs: Any) -> Any:
        if _builder_thread == threading.get_ident() and get.peek() is None:  # type: ignore[attr-defined]
            if args or kwargs:
                raise RuntimeError("get_config_manager() takes no arguments while the manager is being built")
            return _ConfigStub()
        manager = get(*args, **kwargs)
        repair_loggers_if_due()  # also for a built manager: the logging lock may have been busy before
        return manager

    return guarded


def repair_loggers_if_due() -> None:
    """Reconfigure the loggers once a manager exists, if one may have read a default (#23781)."""
    global defaults_used_for_logging
    if not defaults_used_for_logging:
        return
    loggers = getattr(sys.modules.get("autobot_shared.logging_manager"), "LoggingManager", None)
    if loggers is None:
        return
    defaults_used_for_logging = False  # first: the reads below come back here
    if not loggers.reapply_configuration():
        defaults_used_for_logging = True  # the logging lock was busy: the next caller tries again


def _not_ready(what: str) -> ConfigNotReadyError:
    return ConfigNotReadyError(f"cannot {what}: the config manager is not built yet, so the write would be lost")


def _get(key, default=None):
    return default


def _get_nested(path, default=None):
    global defaults_used_for_logging
    if str(path).startswith("logging."):
        defaults_used_for_logging = True
    return default


def _get_nested_loaded(path, default=None):
    return default


def _get_nested_copy(path, default=None):
    return deepcopy(default)


def _get_redis_config():
    """SSOT fallback so redis_client.get_redis_client() survives re-entry (#3491).

    Issue #12748: mirrors the canonical superset shape returned by
    config.service_config.ServiceConfigMixin.get_redis_config(). Reads the SSOT proxy
    directly (no manager/mixin call) to avoid re-entering the circular-import path.
    #19232: the database number comes from the one name -> number table.
    """
    from autobot_shared.redis_management.database_names import database_number

    return {
        "enabled": _ssot_config.redis.enabled,
        "host": _ssot_config.vm.redis,
        "port": int(_ssot_config.port.redis),
        "password": _ssot_config.redis.password,
        "username": _ssot_config.redis.username,
        "db": database_number("main"),
    }


def _get_llm_config():
    return {}


def _reload():
    """Nothing is loaded yet, and the build reads the files itself."""


def _validate_config():
    return {}


def _set(key, value):
    raise _not_ready(f"set {key!r}")


def _set_nested(path, value):
    raise _not_ready(f"set {path!r}")


async def _load_config_async(config_type="main", use_cache=True):
    return {}


async def _save_config_async(config_type, data, *, chosen=frozenset(), replaced=()):
    raise _not_ready(f"save the {config_type!r} config")


async def _get_config_value_async(config_type, key, default=None):
    return default


async def _set_config_value_async(config_type, key, value):
    raise _not_ready(f"set {key!r} in the {config_type!r} config")


# Manager method name -> the answer before there is a manager; parameters match the real method's.
_ANSWERS: "dict[str, Callable[..., Any]]" = {
    "get": _get,
    "get_nested": _get_nested,
    "get_nested_loaded": _get_nested_loaded,
    "get_nested_copy": _get_nested_copy,
    "get_redis_config": _get_redis_config,
    "get_llm_config": _get_llm_config,
    "reload": _reload,
    "validate_config": _validate_config,
    "set": _set,
    "set_nested": _set_nested,
    "load_config_async": _load_config_async,
    "save_config_async": _save_config_async,
    "get_config_value_async": _get_config_value_async,
    "set_config_value_async": _set_config_value_async,
}


def _until_built(name: str, answer: Callable[..., Any]) -> Callable[..., Any]:
    """*answer*, unless a manager exists by the time of the call: a caller may keep the bound method."""
    if inspect.iscoroutinefunction(answer):

        @functools.wraps(answer)
        async def call_async(*args, **kwargs):
            real = _real_manager()
            target = answer if real is None else getattr(real, name)
            return await target(*args, **kwargs)

        return call_async

    @functools.wraps(answer)
    def call(*args, **kwargs):
        real = _real_manager()
        target = answer if real is None else getattr(real, name)
        return target(*args, **kwargs)

    return call


class _ConfigStub:
    """Stand-in returned during re-entrant config init (#1862), forwarding once a manager exists (#23781)."""

    def __getattr__(self, name: str) -> Any:
        real = _real_manager()
        if real is not None:
            return getattr(real, name)
        if name not in _ANSWERS:
            raise AttributeError(f"{name!r} is not available: the config manager is not built yet")
        return _until_built(name, _ANSWERS[name])

    def __setattr__(self, name: str, value: Any) -> None:
        real = _real_manager()
        if real is None:
            raise _not_ready(f"assign {name!r}")
        setattr(real, name, value)

    def __delattr__(self, name: str) -> None:
        real = _real_manager()
        if real is None:
            raise _not_ready(f"delete {name!r}")
        delattr(real, name)

    def __bool__(self) -> bool:
        # The manager is truthy. False made ``config_manager or get_config_manager()`` build during a build.
        return True

    @property  # type: ignore[misc]
    def __class__(self) -> type:
        """``isinstance(stub, ConfigManager)`` answers as the manager would, once there is one."""
        real = _real_manager()
        return _ConfigStub if real is None else real.__class__
