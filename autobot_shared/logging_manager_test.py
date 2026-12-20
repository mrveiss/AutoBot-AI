# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for LoggingManager's console handler (#12506).

Prior to this fix, the console handler in ``LoggingManager.get_logger`` was
gated on ``_get_config_manager().get("deployment.mode", "local") ==
"local"`` — a dead/no-op condition (flat-key lookup, key never set) that
always fell through to the ``"local"`` default. Per #12488 the console
handler is meant to be unconditional in every mode (systemd captures
stdout/stderr into the real log files), so this test proves:

1. ``get_logger()`` always attaches a console handler (no mode gate).
2. That handler still routes DEBUG/INFO -> stdout, WARNING+ -> stderr
   (the #12488 split), with no regression from removing the gate.
"""

import logging
import logging.handlers
import sys
import types

import pytest

from autobot_shared.logging_manager import LoggingManager, _ConfigManagerFallback, _get_config_manager
from autobot_shared.stream_logging import MaxLevelFilter


def _console_handlers(logger: logging.Logger) -> list[logging.StreamHandler]:
    return [
        h
        for h in logger.handlers
        if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.handlers.RotatingFileHandler)
    ]


def test_get_logger_always_attaches_console_handlers():
    """Console handler is unconditional — no deployment-mode gate (#12506)."""
    logger = LoggingManager.get_logger("logging_manager_test.always_on", "debug")
    console_handlers = _console_handlers(logger)

    assert len(console_handlers) == 2, "expected one stdout + one stderr handler regardless of mode"


def test_console_handlers_split_info_to_stdout_and_warning_to_stderr(capsys):
    """No regression from removing the gate: #12488 level split still holds."""
    logger = LoggingManager.get_logger("logging_manager_test.level_split", "debug")
    logger.propagate = False

    logger.info("info-line-12506")
    logger.warning("warn-line-12506")

    captured = capsys.readouterr()
    assert "info-line-12506" in captured.out
    assert "warn-line-12506" not in captured.out
    assert "warn-line-12506" in captured.err
    assert "info-line-12506" not in captured.err


def test_exactly_one_console_handler_carries_the_max_level_filter():
    """Exactly one of the two console handlers is the stdout side (belt-and-
    suspenders MaxLevelFilter rejecting WARNING+), the other is the stderr
    side (setLevel(WARNING), no filter)."""
    logger = LoggingManager.get_logger("logging_manager_test.filter_check", "debug")
    console_handlers = _console_handlers(logger)

    with_filter = [h for h in console_handlers if any(isinstance(f, MaxLevelFilter) for f in h.filters)]
    without_filter = [h for h in console_handlers if h not in with_filter]

    assert len(with_filter) == 1
    assert len(without_filter) == 1
    assert without_filter[0].level == logging.WARNING


# --- _get_config_manager fallback (#23026) ---------------------------------------


def _warnings(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "autobot_shared.logging_manager" and r.levelno == logging.WARNING]


@pytest.mark.parametrize("config_module", [None, types.ModuleType("config")], ids=["no-config-module", "no-attribute"])
def test_an_absent_config_manager_falls_back_silently(monkeypatch, caplog, config_module):
    monkeypatch.setitem(sys.modules, "config", config_module)
    with caplog.at_level(logging.WARNING, logger="autobot_shared.logging_manager"):
        assert isinstance(_get_config_manager(), _ConfigManagerFallback)
    assert not _warnings(caplog)


_CPYTHON_CYCLE = (
    "cannot import name 'config_manager' from partially initialized module 'config' "
    "(most likely due to a circular import) (/opt/x/config/__init__.py)"
)


@pytest.mark.parametrize(
    ("message", "failing_module"),
    [(_CPYTHON_CYCLE, "config"), ("partially initialized module", "autobot_shared.ssot_config")],
    ids=["real-cpython-cycle-in-config", "cycle-in-another-module"],
)
def test_any_other_import_error_falls_back_but_warns_naming_the_issue(monkeypatch, caplog, message, failing_module):
    """A failure INSIDE ``config`` (an import cycle) is a real fault: fall back, but never silently (#23026)."""

    class _Cyclic(types.ModuleType):
        def __getattr__(self, name):
            raise ImportError(message, name=failing_module)

    monkeypatch.setitem(sys.modules, "config", _Cyclic("config"))
    with caplog.at_level(logging.WARNING, logger="autobot_shared.logging_manager"):
        assert isinstance(_get_config_manager(), _ConfigManagerFallback)
    records = _warnings(caplog)
    assert len(records) == 1 and "#23026" in records[0].getMessage()
    assert records[0].exc_info is not None
