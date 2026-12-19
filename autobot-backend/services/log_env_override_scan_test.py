# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Matcher, scan and atomic purge of the pre-#23427 env-override log lines (#23456)."""

import logging
import os
import stat

import pytest

from services import log_env_override_scan as scan

SECRET = "s3cr3t-value-123"  # pragma: allowlist secret
_PREFIX = "2026-12-01 10:00:00,123 - config.loader - INFO - Applied environment override: AUTOBOT_REDIS_PASSWORD"
OLD = f"{_PREFIX} = {SECRET}\n"
NEW = f"{_PREFIX} -> redis.password\n"
OTHER = "2026-12-01 10:00:02,000 - backend - INFO - started\n"


@pytest.fixture
def logs(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_LOGS_DIR", str(tmp_path))
    return tmp_path


def _drop(line: str) -> bool:
    return next(iter(scan.classify([line])))[1]


def test_matches_pre_23427_line_with_value():
    assert _drop(OLD)
    assert _drop(OLD.replace("config.loader", "autobot_backend.config.loader"))


def test_keeps_post_23427_line():
    assert not _drop(NEW)


def test_keeps_unrelated_lines_quoting_the_phrase():
    assert not _drop(OLD.replace("config.loader", "other.module"))
    assert not _drop(OLD.replace("INFO", "WARNING"))
    assert not _drop("note: Applied environment override: X = 1\n")


def test_continuation_lines_of_a_matched_value_are_dropped_until_next_timestamp():
    kept = [ln for ln, drop in scan.classify([OTHER, OLD, "second line of value\n", NEW, "x\n"]) if not drop]
    assert kept == [OTHER, NEW, "x\n"]


def test_scan_counts_per_file_and_returns_no_text(logs, caplog):
    (logs / "backend.log").write_text(OTHER + OLD + OLD, encoding="utf-8")
    (logs / "clean.log").write_text(OTHER + NEW, encoding="utf-8")
    with caplog.at_level(logging.DEBUG):
        result = scan.scan_log_files()
    assert [(f.name, f.matches) for f in result.files] == [("backend.log", 2)]
    assert SECRET not in repr(result) and SECRET not in caplog.text


def test_scan_lists_but_ignores_symlink_gz_and_backup(logs, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "x.log"
    outside.write_text(OLD, encoding="utf-8")
    (logs / "link.log").symlink_to(outside)
    (logs / "old.log.1.gz").write_bytes(b"gz")
    (logs / "backup").mkdir()
    (logs / "backup" / "b.log").write_text(OLD, encoding="utf-8")
    result = scan.scan_log_files()
    assert result.files == []
    assert result.out_of_scope == ["backup/b.log", "old.log.1.gz"]
    assert scan.purge_all().files == []
    assert outside.read_text(encoding="utf-8") == OLD


def test_purge_is_atomic_keeps_mode_and_other_lines(logs):
    path = logs / "backend.log"
    path.write_text(OTHER + OLD + NEW, encoding="utf-8")
    os.chmod(path, 0o640)
    assert scan.purge_log_file(path) == 1
    assert path.read_text(encoding="utf-8") == OTHER + NEW
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert [p.name for p in logs.iterdir()] == ["backend.log"]


def test_purge_is_idempotent(logs):
    path = logs / "backend.log.1"
    path.write_text(OTHER + OLD, encoding="utf-8")
    assert scan.purge_log_file(path) == 1
    before = path.stat()
    assert scan.purge_log_file(path) == 0
    assert path.stat().st_ino == before.st_ino and path.stat().st_mtime_ns == before.st_mtime_ns


def test_purge_failure_leaves_original_and_no_temp(logs, monkeypatch):
    path = logs / "backend.log"
    path.write_text(OLD + OTHER, encoding="utf-8")

    def boom(*_a, **_k):
        raise OSError("disk")

    monkeypatch.setattr(scan.os, "replace", boom)
    with pytest.raises(OSError):
        scan.purge_log_file(path)
    assert path.read_text(encoding="utf-8") == OLD + OTHER
    assert [p.name for p in logs.iterdir()] == ["backend.log"]


def test_oversize_file_is_skipped_and_named(logs, monkeypatch):
    (logs / "big.log").write_text(OLD, encoding="utf-8")
    monkeypatch.setattr(scan, "MAX_FILE_BYTES", 5)
    assert scan.scan_log_files().skipped == ["big.log"]
    report = scan.purge_all()
    assert report.skipped == ["big.log"] and (logs / "big.log").read_text(encoding="utf-8") == OLD


def test_live_handler_keeps_logging_after_purge(logs):
    path = logs / "backend.log"
    handler = logging.FileHandler(path, encoding="utf-8")
    lg = logging.getLogger("test23456.live")
    lg.handlers = [handler]
    lg.propagate = False
    lg.setLevel(logging.INFO)
    try:
        lg.info("keep-before")
        path.write_text(path.read_text(encoding="utf-8") + OLD, encoding="utf-8")
        assert scan.purge_log_file(path) == 1
        lg.info("after-purge")
        handler.flush()
        text = path.read_text(encoding="utf-8")
        assert "keep-before" in text and "after-purge" in text and SECRET not in text
    finally:
        handler.close()
        lg.handlers = []
