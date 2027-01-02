# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Centralized stdout/stderr log-stream routing (#12488).

Systemd captures each service's raw stdout into an info/access log file and
its raw stderr into an error log file (``StandardOutput=append:...``,
``StandardError=append:...`` — see #12464). Two independent code paths were
sending INFO-level output to stderr regardless of level, flooding
``*-error.log`` with benign lines (e.g. uvicorn's "WebSocket ... [accepted]"
and websockets' "connection open"):

1. Uvicorn's own default ``LOGGING_CONFIG`` sends everything logged via the
   ``uvicorn``/``uvicorn.error`` logger (startup banner, connection
   lifecycle, warnings, errors) to a single stderr ``StreamHandler`` —
   only the separate ``uvicorn.access`` logger goes to stdout.
2. ``autobot_shared.logging_manager.LoggingManager`` attached a bare
   ``logging.StreamHandler()`` (which defaults to ``sys.stderr`` and has no
   level filter) as a "console handler" to every logger it configures.

This module is the single source of truth for the fix: split any logger's
output so DEBUG/INFO goes to stdout and WARNING+ goes to stderr, without
changing formats or the level of what is emitted. Reused by:

- ``autobot_shared/logging_manager.py`` (per-module console handler)
- ``autobot_shared/uvicorn_log_config.json`` (loaded by
  ``load_uvicorn_log_config()`` for ``uvicorn.run(log_config=...)``, and
  referenced directly via the uvicorn CLI's ``--log-config`` flag from the
  systemd ``ExecStart=`` lines for autobot-backend and autobot-slm-backend)
"""

import json
import logging
import sys
from pathlib import Path

_UVICORN_LOG_CONFIG_PATH = Path(__file__).parent / "uvicorn_log_config.json"

# Set by route_console_to_stderr(): the process's stdout is a machine interface (#22044).
_stdout_is_machine_interface = False


def route_console_to_stderr() -> None:
    """Make every stdout log handler built from now on write to stderr (#22044).

    For a CLI whose stdout is parsed (the deletion planner's JSON, read by ansible). Call it
    before importing a module that calls ``get_logger`` at import time: handlers made earlier
    keep the stream they were built with.
    """
    global _stdout_is_machine_interface
    _stdout_is_machine_interface = True


class MaxLevelFilter(logging.Filter):
    """Reject any log record at or above ``max_level``.

    Pairs with a sibling handler whose own ``level`` is set to
    ``max_level`` — together the two handlers split a single logger's
    output across streams by level without touching format or level of
    what gets emitted.
    """

    def __init__(self, max_level: int) -> None:
        super().__init__()
        self.max_level = max_level

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno < self.max_level


class EmitOnceFilter(logging.Filter):
    """Let one record through a given sink once, however many loggers on its path carry that sink (#21773).

    Every managed logger owns its handlers and still propagates, so a package logger
    (``get_logger("chat_workflow")``) and a module under it (``chat_workflow.manager``) both write each
    record to the same file and to stdout/stderr. The first handler of a ``sink`` to see a record writes it;
    later ones with the same ``sink`` drop it. Add it LAST on a handler, so a record another filter rejects
    is not marked as written.

    Order dependency: the filter marks the record the moment it passes it. A filter added after this one that
    rejects the record leaves the sink marked as written though nothing was written, and every later handler of
    that sink then drops the record too -- it is lost for that sink. ``logging`` runs a handler's filters in the order
    they were added, so ``addFilter(EmitOnceFilter(...))`` must be the last ``addFilter`` call on the handler
    (``build_stdout_handler`` below shows the order).
    """

    def __init__(self, sink: str) -> None:
        super().__init__()
        self.sink = sink

    def filter(self, record: logging.LogRecord) -> bool:
        written = record.__dict__.setdefault("_autobot_sinks", set())
        if self.sink in written:
            return False
        written.add(self.sink)
        return True


def build_stdout_handler(formatter: logging.Formatter | None = None) -> logging.StreamHandler:
    """Build a DEBUG/INFO handler writing to stdout (WARNING+ filtered out); stderr after route_console_to_stderr()."""
    handler = logging.StreamHandler(sys.stderr if _stdout_is_machine_interface else sys.stdout)
    if formatter is not None:
        handler.setFormatter(formatter)
    handler.addFilter(MaxLevelFilter(logging.WARNING))
    handler.addFilter(EmitOnceFilter("stdout"))
    return handler


def build_stderr_handler(formatter: logging.Formatter | None = None) -> logging.StreamHandler:
    """Build a WARNING+ handler writing to stderr."""
    handler = logging.StreamHandler(sys.stderr)
    if formatter is not None:
        handler.setFormatter(formatter)
    handler.setLevel(logging.WARNING)
    handler.addFilter(EmitOnceFilter("stderr"))
    return handler


def _writes_to_a_std_stream(handler: logging.Handler) -> bool:
    """True for a handler of the kind ``basicConfig`` adds: a plain ``StreamHandler`` on stdout or stderr.

    The exact type, so that a file handler or a test's capture handler (both subclasses) never counts.
    """
    std = (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__)
    return type(handler) is logging.StreamHandler and handler.stream in std


def root_console_handlers() -> list[logging.Handler]:
    """The console handlers ``own_root_console`` put on the root logger."""
    return [h for h in logging.getLogger().handlers if getattr(h, "_autobot_root", False)]


def reformat_root_console(formatter: logging.Formatter) -> None:
    """Give the root console handlers *formatter*, except those holding a format the entry point chose."""
    for handler in root_console_handlers():
        if not getattr(handler, "_autobot_entry_point_format", False):
            handler.setFormatter(formatter)


def _chosen_format(handlers: list[logging.Handler]) -> logging.Formatter | None:
    """The formatter of the first handler that has one other than ``basicConfig``'s default, else None."""
    for handler in handlers:
        formatter = handler.formatter
        if formatter is not None and getattr(formatter, "_fmt", None) != logging.BASIC_FORMAT:
            return formatter
    return None


def own_root_console(formatter: logging.Formatter, level: int) -> None:
    """Give the root logger the console handlers, once, so one record is written as one line (#17629).

    A managed logger writes with its own handlers and still propagates. A root handler added by
    ``basicConfig`` (any imported module may call it) then wrote every record a second time. The root
    handlers built here share the managed loggers' sinks, so they drop what is already written and write
    what no managed logger owns (third-party and plain ``getLogger`` loggers). With root handlers in place
    a later ``basicConfig`` does nothing; an earlier one's stdout/stderr handler is replaced. A root that
    already has these sinks (the SLM backend's own setup) is left as it is.

    An entry point's own choice wins over *formatter* and *level*: a format it gave the replaced handler
    is kept, and so is its root level (a level other than the untouched WARNING, or any level set along
    with such a format).
    """
    root = logging.getLogger()
    if any(isinstance(f, EmitOnceFilter) for h in root.handlers for f in h.filters):
        return
    replaced = [h for h in root.handlers if _writes_to_a_std_stream(h)]
    for handler in replaced:
        root.removeHandler(handler)
    chosen = _chosen_format(replaced)
    for handler in (build_stdout_handler(chosen or formatter), build_stderr_handler(chosen or formatter)):
        handler._autobot_root = True  # type: ignore[attr-defined]
        handler._autobot_entry_point_format = chosen is not None  # type: ignore[attr-defined]
        root.addHandler(handler)
    if chosen is None and root.level == logging.WARNING:
        root.setLevel(level)


def load_uvicorn_log_config() -> dict:
    """Load the shared stdout/stderr-split uvicorn logging config.

    Single JSON source of truth for both the ``uvicorn --log-config`` CLI
    flag (systemd ``ExecStart=``) and ``uvicorn.run(log_config=...)``
    (standalone/dev entry points) so backend and slm-backend never drift.
    """
    with _UVICORN_LOG_CONFIG_PATH.open(encoding="utf-8") as f:
        return json.load(f)
