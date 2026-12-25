# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Give loggers built while the config manager was being built the configured settings (#23781).

``logging_manager`` configures a logger once, when it is made. One made during the build read the
stand-in's defaults, so its level, format and file are applied again once the manager exists. This
uses ``LoggingManager``'s private state, as that module offers no call for it.
"""

import logging
import sys
from typing import Any

from autobot_shared.stream_logging import EmitOnceFilter
from config import manager_stub

_CONSOLE_SINKS = ("stdout", "stderr")


def repair_if_due() -> None:
    """Call once the manager is published. Does nothing unless a logger read a default.

    Never waits for the logging lock: the caller may hold a lock that its holder needs. A busy lock
    leaves the repair due for the next caller.
    """
    if not manager_stub.defaults_used_for_logging:
        return
    module: Any = sys.modules.get("autobot_shared.logging_manager")
    loggers: Any = getattr(module, "LoggingManager", None)
    if loggers is None:
        return
    if not loggers._lock.acquire(blocking=False):
        return
    try:
        if manager_stub.defaults_used_for_logging:
            manager_stub.defaults_used_for_logging = False  # first: the reads below come back here
            _apply_configuration(module, loggers)
    finally:
        loggers._lock.release()


def _is_console(handler: logging.Handler) -> bool:
    """True for the stdout and stderr handlers ``LoggingManager`` builds."""
    return any(isinstance(f, EmitOnceFilter) and f.sink in _CONSOLE_SINKS for f in handler.filters)


def _apply_configuration(module: Any, loggers: Any) -> None:
    """Level, format and file for every logger made so far; called under the logging lock."""
    stale = set(loggers._file_handlers.values())
    loggers._file_handlers.clear()  # a cached handler keeps the path, format and rotation it was built with
    formatter = loggers._get_formatter()
    override = loggers._level_override
    default_level = logging.getLevelName(module._DEFAULT_LOG_LEVEL)
    level = module._config_log_level()
    for key, logger in list(loggers._loggers.items()):
        # Only a level still at the default: set_level() or the module itself may have chosen one since.
        if override is None and logger.level == default_level:
            logger.setLevel(level)
        for handler in list(logger.handlers):
            if handler in stale:
                logger.removeHandler(handler)
            elif _is_console(handler):
                handler.setFormatter(formatter)
        if loggers._file_logging_enabled and key in loggers._managed:
            loggers._attach_file_handler(logger, loggers._managed[key][1])
    for handler in stale:
        handler.close()
