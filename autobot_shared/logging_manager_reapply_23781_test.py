# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Reapplying the logging configuration while loggers are being built or used (#23781)."""

import logging
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from autobot_shared import logging_manager
from autobot_shared.log_dir import FirstWriteFileHandler
from autobot_shared.logging_manager import LoggingManager, setup_logging
from autobot_shared.logging_once import reset_log_once


class _Settings:
    """A config manager whose answers a test can change, and which can act on a read."""

    def __init__(self) -> None:
        self.values: dict[str, object] = {}
        self.on_read = lambda key: None

    def get_nested(self, key: str, default: object = None) -> object:
        self.on_read(key)
        return self.values.get(key, default)


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_Settings]:
    monkeypatch.setenv("AUTOBOT_LOGS_DIR", str(tmp_path / "logs"))
    reset_log_once()
    for name, value in {
        "_loggers": {},
        "_managed": {},
        "_file_handlers": {},
        "_file_logging_enabled": False,
        "_file_logging_disabled": False,
        "_level_override": None,
        "_building_depth": 0,
        "_reapply_due": False,
    }.items():
        monkeypatch.setattr(LoggingManager, name, value)
    current = _Settings()
    monkeypatch.setattr(logging_manager, "_get_config_manager", lambda: current)
    yield current
    for handler in LoggingManager._file_handlers.values():
        handler.close()
    for logger, _ in LoggingManager._managed.values():
        logger.handlers = []


def _logger() -> logging.Logger:
    return LoggingManager.get_logger(f"reapply_23781.{uuid.uuid4().hex}")


def _files(logger: logging.Logger) -> list[str]:
    return [h.baseFilename for h in logger.handlers if isinstance(h, FirstWriteFileHandler)]


@pytest.mark.parametrize("build", ["get_logger", "setup_logging"])
def test_a_reapply_asked_for_while_a_handler_is_built_leaves_one_file_handler(
    build: str, settings: _Settings, tmp_path: Path
) -> None:
    configured, asked = str(tmp_path / "configured.log"), []

    def configuration_arrives(key: str) -> None:
        if key == "logging.rotation.max_bytes" and not asked:  # the default path has been read already
            settings.values["logging.file_handlers.backend"] = configured
            asked.append(False)  # first: the reapply itself reads this key
            asked[0] = LoggingManager.reapply_configuration()

    if build == "get_logger":
        setup_logging()
        settings.on_read = configuration_arrives
        logger = _logger()
    else:
        logger = _logger()
        settings.on_read = configuration_arrives
        setup_logging()
    assert asked == [True]
    assert _files(logger) == [configured]


def test_a_record_logged_while_handlers_are_swapped_sees_a_whole_list(settings: _Settings) -> None:
    setup_logging()
    logger = _logger()
    before = logger.handlers
    kept = list(before)
    LoggingManager.reapply_configuration()
    assert before == kept, "the list a concurrent record walks through was changed under it"
    assert len(logger.handlers) == len(kept)


def test_a_replaced_handler_does_not_open_its_file_again(settings: _Settings, tmp_path: Path) -> None:
    setup_logging()
    logger = _logger()
    old = next(h for h in logger.handlers if isinstance(h, FirstWriteFileHandler))
    settings.values["logging.file_handlers.backend"] = str(tmp_path / "configured.log")
    LoggingManager.reapply_configuration()
    old.handle(logging.makeLogRecord({"msg": "late", "levelno": logging.ERROR}))
    assert old.stream is None and not Path(old.baseFilename).exists()


def test_a_handler_closed_by_a_library_still_writes(settings: _Settings) -> None:
    """``logging.config`` closes every handler there is; the backend's migrations call it in process."""
    setup_logging()
    logger = _logger()
    handler = next(h for h in logger.handlers if isinstance(h, FirstWriteFileHandler))
    logger.error("before")
    handler.close()
    logger.error("after")
    handler.flush()
    text = Path(handler.baseFilename).read_text(encoding="utf-8")
    assert "before" in text and "after" in text
