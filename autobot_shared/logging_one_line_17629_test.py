# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""One call writes one line, with the root logger as a service has it (#17629, #21773).

Cause: a script the backend imports called ``logging.basicConfig``, which put a stderr handler on the
root logger. Every managed logger writes with its own handlers and still propagates, so each record was
written again by the root handler. ``setup_logging()`` now owns the root console.
"""

from __future__ import annotations

import contextlib
import io
import logging
import sys
import uuid
from collections.abc import Iterator

import pytest

from autobot_shared.logging_manager import LoggingManager, setup_logging
from autobot_shared.stream_logging import root_console_handlers


@contextlib.contextmanager
def _service_tree(monkeypatch, tmp_path, basic_config: str) -> Iterator[tuple[io.StringIO, io.StringIO]]:
    """A fresh process's logger tree: empty root, captured stdout/stderr, own log file.

    *basic_config* adds the handler ``basicConfig`` adds, "before" or "after" the first setup call.
    A context, not a fixture: pytest's own root handlers must be back before the test phase ends.
    """
    out, err = io.StringIO(), io.StringIO()
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", out)
        patch.setattr(sys, "stderr", err)
        patch.setattr(logging.root, "handlers", [])
        patch.setattr(logging.root, "level", logging.WARNING)
        patch.setattr("autobot_shared.logging_manager._log_file_path", lambda _t: str(tmp_path / "app.log"))
        patch.setattr(LoggingManager, "_file_handlers", {})
        patch.setattr(LoggingManager, "_managed", {})
        patch.setattr(LoggingManager, "_file_logging_enabled", False)
        # The flood guard counts per call site, and every case here logs from the same one.
        patch.setattr("autobot_shared.logging_manager.get_flood_filter", lambda: None)
        if basic_config == "before":
            _basic_config()
        setup_logging()
        setup_logging()  # twice: no second set of handlers
        if basic_config == "after":
            logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
        yield out, err
    logging.root.setLevel(logging.root.level)  # the restored level, with every logger's level cache cleared


def _basic_config() -> None:
    """The handler ``basicConfig(format="%(levelname)s: %(message)s")`` puts on an empty root."""
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    logging.root.addHandler(handler)
    logging.root.setLevel(logging.INFO)


def _lines(out: io.StringIO, err: io.StringIO, marker: str) -> list[str]:
    return [line for line in (out.getvalue() + err.getvalue()).splitlines() if marker in line]


@pytest.mark.parametrize("basic_config", ["before", "after"])
@pytest.mark.parametrize("level", [logging.INFO, logging.WARNING, logging.ERROR])
@pytest.mark.parametrize("kind", ["managed", "managed_child", "unmanaged"])
def test_one_call_writes_one_line(monkeypatch, tmp_path, basic_config, level, kind):
    package = f"oneline{uuid.uuid4().hex[:8]}"
    with _service_tree(monkeypatch, tmp_path, basic_config) as (out, err):
        parent = LoggingManager.get_logger(package)
        logger = {
            "managed": parent,
            "managed_child": LoggingManager.get_logger(f"{package}.child"),
            "unmanaged": logging.getLogger(f"{package}_plain.module"),
        }[kind]
        logger.log(level, "marker-17629")

        assert len(_lines(out, err, "marker-17629")) == 1
        assert len(_lines(err if level >= logging.WARNING else out, io.StringIO(), "marker-17629")) == 1
        assert len(root_console_handlers()) == 2


def test_setup_keeps_a_capture_handler_on_the_root(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(LoggingManager, "_file_logging_enabled", True)  # root setup only, no file handlers
    before, level = list(logging.root.handlers), logging.root.level
    try:
        setup_logging()
        logging.getLogger(f"oneline{uuid.uuid4().hex[:8]}").warning("captured-17629")

        assert "captured-17629" in caplog.text
    finally:
        for handler in root_console_handlers():
            if handler not in before:
                logging.root.removeHandler(handler)
        logging.root.setLevel(level)


@pytest.mark.parametrize("chosen", [logging.DEBUG, logging.WARNING, logging.ERROR])
def test_an_entry_points_own_level_and_format_are_kept(monkeypatch, tmp_path, chosen):
    name = f"oneline{uuid.uuid4().hex[:8]}.plain"
    with _service_tree(monkeypatch, tmp_path, "neither") as (out, err):
        logging.root.handlers = []  # start again, as an entry point that configures the root first
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("worker[7] %(message)s"))
        logging.root.addHandler(handler)
        logging.root.setLevel(chosen)

        setup_logging()
        logging.getLogger(name).critical("marker-17629")

        assert logging.root.level == chosen
        assert _lines(out, err, "marker-17629") == ["worker[7] marker-17629"]


def test_an_untouched_root_takes_the_configured_level(monkeypatch, tmp_path):
    with _service_tree(monkeypatch, tmp_path, "neither"):
        assert logging.root.level == logging.INFO
