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
    assert scan.scan_log_files().skipped == ["big.log: too large"]
    report = scan.purge_all()
    assert report.skipped == ["big.log: too large"] and (logs / "big.log").read_text(encoding="utf-8") == OLD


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


def test_append_after_the_read_leaves_file_untouched_and_reports_failed(logs, monkeypatch):
    path = logs / "backend.log"
    path.write_text(OTHER + OLD, encoding="utf-8")
    real = scan._write_filtered

    def append_after_read(src_fd, tmp_fd):
        dropped = real(src_fd, tmp_fd)
        with open(path, "a", encoding="utf-8") as fh:  # another writer lands a record after the read
            fh.write(OTHER)
        return dropped

    monkeypatch.setattr(scan, "_write_filtered", append_after_read)
    report = scan.purge_all()
    assert report.failed == ["backend.log"] and report.files == []
    assert path.read_text(encoding="utf-8") == OTHER + OLD + OTHER
    assert [p.name for p in logs.iterdir()] == ["backend.log"]


def test_symlink_and_non_regular_file_are_refused_at_open(logs, tmp_path_factory):
    target = tmp_path_factory.mktemp("t") / "x.log"
    target.write_text(OLD, encoding="utf-8")
    (logs / "link.log").symlink_to(target)
    (logs / "dir.log").mkdir()
    with pytest.raises(OSError):
        scan._open_source(logs / "link.log")
    with pytest.raises(scan.PurgeRefused):
        scan._open_source(logs / "dir.log")
    assert target.read_text(encoding="utf-8") == OLD


def test_continuation_is_capped_and_the_rest_is_kept(monkeypatch):
    monkeypatch.setattr(scan, "MAX_CONTINUATION", 3)
    lines = [OLD] + [f"cont {i}\n" for i in range(6)]
    kept = [ln for ln, drop in scan.classify(lines) if not drop]
    assert kept == ["cont 3\n", "cont 4\n", "cont 5\n"]


def test_record_shaped_and_uvicorn_lines_end_the_continuation():
    other_format = "01/12/2026 10:00:03 - worker - ERROR - boom\n"
    uvicorn = "INFO:     127.0.0.1:1234 - GET /x 200\n"
    kept = [ln for ln, drop in scan.classify([OLD, other_format, OLD, uvicorn]) if not drop]
    assert kept == [other_format, uvicorn]


def test_unsafe_name_is_skipped_and_never_echoed(logs):
    (logs / "bad name$.log").write_text(OLD, encoding="utf-8")
    result = scan.scan_log_files()
    assert result.files == [] and result.skipped == ["1 file(s): unsafe name"]
    assert "bad" not in repr(result) and scan.purge_all().failed == []
    assert (logs / "bad name$.log").read_text(encoding="utf-8") == OLD


def test_files_beyond_the_limit_are_listed_as_skipped(logs, monkeypatch):
    for name in ("a.log", "b.log", "c.log"):
        (logs / name).write_text(OLD, encoding="utf-8")
    monkeypatch.setattr(scan, "MAX_FILES", 1)
    assert scan.scan_log_files().skipped == ["b.log: over the file limit", "c.log: over the file limit"]
    assert [f.name for f in scan.scan_log_files().files] == ["a.log"]


def test_handler_is_matched_by_samefile_not_by_spelling(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    handler = logging.FileHandler(tmp_path / "link" / "backend.log", encoding="utf-8")
    lg = logging.getLogger("test23456.samefile")
    lg.handlers, lg.propagate = [handler], False
    lg.setLevel(logging.INFO)
    try:
        lg.info("x")
        assert scan._handlers_for(real / "backend.log") == [handler]
        assert scan._handlers_for(real / "missing.log") == []
    finally:
        handler.close()
        lg.handlers = []
