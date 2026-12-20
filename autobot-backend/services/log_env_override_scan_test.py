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
LATE = "2026-12-01 10:00:09,000 - backend - INFO - late record\n"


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


def _append_after_nth_copy(monkeypatch, path, nth):
    """Make ``_copy`` append one record to *path* right after its *nth* call (1 = the lock-free copy)."""
    real, calls = scan._copy, []

    def wrapped(src, out, flt, *args):
        real(src, out, flt, *args)
        calls.append(1)
        if len(calls) == nth:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(LATE)

    monkeypatch.setattr(scan, "_copy", wrapped)


def test_record_appended_during_the_copy_survives_and_the_purge_succeeds(logs, monkeypatch):
    path = logs / "backend.log"
    path.write_text(OTHER + OLD, encoding="utf-8")
    _append_after_nth_copy(monkeypatch, path, 1)
    report = scan.purge_all()
    assert report.failed == [] and [(f.name, f.matches) for f in report.files] == [("backend.log", 1)]
    assert path.read_text(encoding="utf-8") == OTHER + LATE


def test_another_process_appending_during_the_swap_leaves_file_untouched_and_failed(logs, monkeypatch):
    path = logs / "backend.log"
    path.write_text(OTHER + OLD, encoding="utf-8")
    _append_after_nth_copy(monkeypatch, path, 2)  # the second call is the locked tail copy
    report = scan.purge_all()
    assert report.failed == ["backend.log"] and report.files == []
    assert path.read_text(encoding="utf-8") == OTHER + OLD + LATE
    assert sorted(p.name for p in logs.iterdir()) == [".purge.lock", "backend.log"]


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


def test_huge_line_is_chunked_and_scan_and_purge_agree(logs, monkeypatch):
    monkeypatch.setattr(scan, "MAX_LINE_CHARS", 256)
    leaked = OLD.rstrip("\n") + "X" * 1000 + "\n"  # the secret tail runs far past the limit
    kept = OTHER.rstrip("\n") + "Y" * 1000 + "\n"  # a kept long line keeps its tail
    path = logs / "backend.log"
    path.write_text(kept + leaked + NEW, encoding="utf-8")
    assert scan.scan_log_files().files == [scan.FileMatch("backend.log", 1)]
    assert scan.purge_all().files == [scan.FileMatch("backend.log", 1)]
    assert path.read_text(encoding="utf-8") == kept + NEW


def test_no_newline_file_is_read_in_bounded_chunks(logs, monkeypatch):
    monkeypatch.setattr(scan, "MAX_LINE_CHARS", 256)
    path = logs / "backend.log"
    path.write_text(OTHER + "Z" * 5000, encoding="utf-8")
    sizes = []
    real = scan._Filter.decide
    monkeypatch.setattr(scan._Filter, "decide", lambda self, chunk: sizes.append(len(chunk)) or real(self, chunk))
    assert scan.count_dropped(path) == 0 and max(sizes) <= 256


def test_owner_group_refusal_keeps_the_purge_and_is_recorded(logs, monkeypatch):
    path = logs / "backend.log"
    path.write_text(OTHER + OLD, encoding="utf-8")

    def refuse(*_a):
        raise PermissionError

    monkeypatch.setattr(scan.os, "fchown", refuse)
    report = scan.purge_all()
    assert path.read_text(encoding="utf-8") == OTHER
    assert report.notes == ["backend.log: owner and group not restored (permission denied)"]


def test_stale_temp_files_of_our_own_pattern_are_swept_and_reported(logs):
    stale = logs / ".backend.log.ab12_cd3.purge.tmp"
    other = logs / ".backend.log.notours.tmp"
    keep = logs / "notes.txt"
    for f in (stale, other, keep):
        f.write_text("x", encoding="utf-8")
    report = scan.purge_all()
    assert report.swept == [".backend.log.ab12_cd3.purge.tmp"]
    assert not stale.exists() and other.exists() and keep.exists()


def test_a_second_concurrent_purge_is_refused_and_touches_nothing(logs):
    path = logs / "backend.log"
    path.write_text(OTHER + OLD, encoding="utf-8")
    stale = logs / ".backend.log.ab12_cd3.purge.tmp"
    stale.write_text("live temp of the running purge", encoding="utf-8")
    with scan._PURGE_LOCK:  # a purge is running in this process
        with pytest.raises(scan.PurgeRefused):
            scan.purge_all()
    assert path.read_text(encoding="utf-8") == OTHER + OLD and stale.exists()


def test_a_purge_in_another_process_is_refused_by_the_directory_flock(logs):
    import fcntl

    path = logs / "backend.log"
    path.write_text(OTHER + OLD, encoding="utf-8")
    holder = os.open(logs / scan._LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)  # what another worker process would hold
    try:
        with pytest.raises(scan.PurgeRefused):
            scan.purge_all()
    finally:
        os.close(holder)
    assert path.read_text(encoding="utf-8") == OTHER + OLD
    assert scan._PURGE_LOCK.acquire(blocking=False)  # the process lock was released by the refusal
    scan._PURGE_LOCK.release()


def test_the_lock_file_is_never_scanned_purged_or_swept(logs):
    (logs / "backend.log").write_text(OTHER + OLD, encoding="utf-8")
    assert scan.purge_all().swept == []
    lock = logs / scan._LOCK_NAME
    assert lock.exists()
    assert not scan._LOG_LIKE.search(lock.name) and not scan._STALE_TMP.match(lock.name)
    result = scan.scan_log_files()
    assert lock.name not in repr(result) and [p.name for p in scan.candidate_files(logs).files] == ["backend.log"]
    assert scan.purge_all().swept == [] and lock.exists()


def test_bare_carriage_return_does_not_hide_a_matched_line(logs):
    path = logs / "backend.log"
    kept = "kept\r\n"  # CRLF endings must round-trip byte for byte
    path.write_bytes((OTHER + kept + "a\r" + OLD + NEW).encode("utf-8"))
    assert scan.count_dropped(path) == 1 and scan.scan_log_files().files == [scan.FileMatch("backend.log", 1)]
    assert scan.purge_all().files == [scan.FileMatch("backend.log", 1)]
    assert path.read_bytes() == (OTHER + kept + NEW).encode("utf-8")


def test_tail_larger_than_the_size_cap_is_refused_before_the_swap(logs, monkeypatch):
    path = logs / "backend.log"
    path.write_text(OTHER + OLD, encoding="utf-8")
    monkeypatch.setattr(scan, "MAX_FILE_BYTES", path.stat().st_size + 5)  # room for 5 bytes of tail only
    _append_after_nth_copy(monkeypatch, path, 1)  # appends LATE (far more than 5 bytes) after the lock-free copy
    report = scan.purge_all()
    assert report.failed == ["backend.log"] and report.files == []
    assert path.read_text(encoding="utf-8") == OTHER + OLD + LATE
    assert sorted(p.name for p in logs.iterdir()) == [".purge.lock", "backend.log"]
