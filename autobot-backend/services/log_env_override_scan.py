# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Find and drop the log lines that captured environment-override VALUES (#23456, #23427, #17038).

Before #23427 ``config.loader`` logged ``Applied environment override: <VAR> = <value>``; a mapped variable can
carry a secret, so those lines hold it. Since #23427 the line reads ``<VAR> -> <config path>`` and is kept.

Scope: every ``*.log`` and ``*.log.<N>`` directly in the logs directory (``resolve_logs_dir()``) whose name is only
``[A-Za-z0-9._-]``, never a symlink or non-regular file, never below the directory. ``*.gz`` archives and ``backup/``
copies are out of scope here and only LISTED by name; purging them is #23494. Files beyond the file cap, over the size
cap or with an unsafe name are reported in ``skipped`` with a reason (an unsafe name is counted, never echoed). A
continuation line (not record-shaped) directly after a matched line is part of the same multi-line value and is
dropped with it, up to a cap, so a stray run can never swallow a log.

Concurrency: the source is opened ``O_NOFOLLOW`` and its mode and identity come from ``fstat`` on that descriptor.
The rewrite copies to a temp file, then under each in-process handler's lock re-checks that the path still has the
same device, inode, size and mtime, and only then ``os.replace``s and resets the handler's stream. A file that
changed (rotation, an append) is left untouched and reported as failed. In-process writers are held off by the
lock; ANOTHER PROCESS appending in the instant between the re-check and the replace still writes to the replaced
file and loses that record, so run the purge when no second process writes the same log (the recheck narrows the
window, it cannot close it).

Nothing here logs, returns or stores a matched line: results carry file names and counts only. The purge is not
reachable except from ``services.log_env_override_purge_action``, which runs only after a human approves (#17038).
"""

from __future__ import annotations

import errno
import logging
import os
import re
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

from autobot_shared.log_dir import resolve_logs_dir
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: At most this many files are scanned or purged in one pass; the rest are listed in ``skipped``.
MAX_FILES = int(os.getenv("AUTOBOT_LOG_ENV_PURGE_MAX_FILES", "50"))
#: A file larger than this is skipped and named, never half-processed.
MAX_FILE_BYTES = int(os.getenv("AUTOBOT_LOG_ENV_PURGE_MAX_FILE_BYTES", str(1024**3)))
#: Most untimestamped continuation lines dropped after one matched line.
MAX_CONTINUATION = int(os.getenv("AUTOBOT_LOG_ENV_PURGE_MAX_CONTINUATION", "20"))
_LISTING_CAP = 100

#: The pre-#23427 shape only: logger ``config.loader``, INFO, a plain variable name, then `` = `` (not `` -> ``).
OLD_LINE = re.compile(r"^.{0,64}? - (?:[\w.]+\.)?config\.loader - INFO - Applied environment override: [A-Za-z_]\w* = ")
#: A line that starts a new record: ISO timestamp, a ``<date> <time> - <logger> - LEVEL - `` shape (any date
#: format), or a uvicorn-style ``LEVEL:`` prefix. Never a continuation of the previous value.
_RECORD_START = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}[ T]\d"
    r"|\S+ \S+ - [\w.]+ - (?:DEBUG|INFO|WARNING|ERROR|CRITICAL) - "
    r"|(?:DEBUG|INFO|WARNING|ERROR|CRITICAL):)"
)
_LOG_LIKE = re.compile(r"\.log(?:\.\d+)?$")
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


class PurgeRefused(OSError):
    """The file is not a regular file, or it changed while being rewritten: it is left untouched."""


@dataclass(frozen=True)
class FileMatch:
    """One file and how many lines (matched plus continuation) would be or were dropped. No text."""

    name: str
    matches: int


@dataclass
class ScanResult:
    """Names and counts only."""

    files: list[FileMatch] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    out_of_scope: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(f.matches for f in self.files)


@dataclass
class Candidates:
    """The files a pass will look at, and the ones it will not, each with a reason."""

    files: list[Path] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def classify(lines: Iterable[str]) -> Iterator[tuple[str, bool]]:
    """Yield ``(line, drop)``: a matched line, and up to ``MAX_CONTINUATION`` non-record lines after it, drop."""
    run: int | None = None  # continuation lines dropped since the match; None when not in a match
    for line in lines:
        if OLD_LINE.match(line):
            run = 0
        elif run is not None and run < MAX_CONTINUATION and not _RECORD_START.match(line):
            run += 1
        else:
            run = None
        yield line, run is not None


def _open_source(path: Path) -> tuple[int, os.stat_result]:
    """Open *path* read-only without following a symlink; refuse anything that is not a regular file."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise PurgeRefused(errno.EINVAL, "not a regular file")
    return fd, info


def _text(fd: int, mode: str):
    return os.fdopen(fd, mode, encoding="utf-8", errors="surrogateescape", newline="")


def count_dropped(path: Path) -> int:
    """How many lines of *path* a purge would drop. Reads only; text is never kept or logged."""
    fd, _info = _open_source(path)
    with _text(fd, "r") as src:
        return sum(1 for _line, drop in classify(src) if drop)


def candidate_files(logs_dir: Path | None = None) -> Candidates:
    """Safe-named regular, non-symlink ``*.log`` / ``*.log.N`` files directly in the logs dir, sorted, capped."""
    root = logs_dir or resolve_logs_dir()
    found = Candidates()
    if not root.is_dir():
        return found
    names = sorted(p for p in root.iterdir() if _LOG_LIKE.search(p.name) and p.is_file() and not p.is_symlink())
    unsafe = [p for p in names if not _SAFE_NAME.match(p.name)]
    safe = [p for p in names if _SAFE_NAME.match(p.name)]
    if unsafe:
        found.skipped.append(f"{len(unsafe)} file(s): unsafe name")
    found.files = safe[:MAX_FILES]
    found.skipped += [f"{p.name}: over the file limit" for p in safe[MAX_FILES:_LISTING_CAP]]
    return found


def out_of_scope_names(logs_dir: Path | None = None) -> list[str]:
    """Safe names of ``*.gz`` archives and ``backup/`` log copies: listed, never touched (#23494)."""
    root = logs_dir or resolve_logs_dir()
    names = [p.name for p in root.glob("*.gz")] if root.is_dir() else []
    backup = root / "backup"
    if backup.is_dir() and not backup.is_symlink():
        names += [f"backup/{p.name}" for p in backup.iterdir() if p.is_file() and not p.is_symlink()]
    return sorted(n for n in names if _SAFE_NAME.match(n.rsplit("/", 1)[-1]))[:_LISTING_CAP]


def _scan_one(path: Path, result: ScanResult) -> None:
    """Add *path* to *result*: oversize and unreadable files go to ``skipped`` with a reason."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            result.skipped.append(f"{path.name}: too large")
        elif (dropped := count_dropped(path)) > 0:
            result.files.append(FileMatch(path.name, dropped))
    except OSError as exc:
        result.skipped.append(f"{path.name}: unreadable ({type(exc).__name__})")


def scan_log_files(logs_dir: Path | None = None) -> ScanResult:
    """Counts per file with at least one match; the rest named in ``skipped``. Reads only."""
    found = candidate_files(logs_dir)
    result = ScanResult(skipped=list(found.skipped), out_of_scope=out_of_scope_names(logs_dir))
    for path in found.files:
        _scan_one(path, result)
    logger.info("Env-override log scan: %d file(s) hold matches, %d line(s)", len(result.files), result.total)
    return result


def _handlers_for(path: Path) -> list[logging.FileHandler]:
    """Every live file handler writing to the same file as *path*, from the root and every named logger."""
    named = [x for x in list(logging.Logger.manager.loggerDict.values()) if isinstance(x, logging.Logger)]
    seen: dict[int, logging.FileHandler] = {}
    for lg in [logging.getLogger(), *named]:
        for h in list(lg.handlers):
            if isinstance(h, logging.FileHandler) and _same_file(h.baseFilename, path):
                seen[id(h)] = h
    return list(seen.values())


def _same_file(a: str | Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:  # a handler whose file does not exist (yet) is not this file
        return False


def _write_filtered(src_fd: int, tmp_fd: int) -> int:
    """Copy the source descriptor minus dropped lines to the temp descriptor; closes both. Returns dropped."""
    dropped = 0
    with _text(src_fd, "r") as src, _text(tmp_fd, "w") as out:
        for line, drop in classify(src):
            if drop:
                dropped += 1
            else:
                out.write(line)
        out.flush()
        os.fsync(out.fileno())
    return dropped


def _stamp(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _commit(path: Path, tmp: str, info: os.stat_result, handlers: list[logging.FileHandler]) -> None:
    """Under every handler's lock: re-check the file is the one that was read, replace it, reset the streams."""
    for h in handlers:
        h.acquire()
    try:
        for h in handlers:
            h.flush()
        if _stamp(os.stat(path, follow_symlinks=False)) != _stamp(info):
            raise PurgeRefused(errno.EBUSY, "changed while being rewritten; left untouched")
        os.chmod(tmp, stat.S_IMODE(info.st_mode))
        os.replace(tmp, path)
        for h in handlers:
            if h.stream is not None:
                h.stream.close()
                h.stream = None  # the handler reopens the new file at its next record
    finally:
        for h in handlers:
            h.release()


def _rewrite(path: Path, handlers: list[logging.FileHandler]) -> int:
    """Atomic rewrite: temp file in the same directory, mode from the read descriptor, ``os.replace``."""
    tmp_fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".purge.tmp")
    try:
        try:
            src_fd, info = _open_source(path)
        except BaseException:
            os.close(tmp_fd)
            raise
        dropped = _write_filtered(src_fd, tmp_fd)
        if dropped:
            _commit(path, tmp, info, handlers)
        return dropped
    finally:
        Path(tmp).unlink(missing_ok=True)


def purge_log_file(path: Path) -> int:
    """Drop the old-shape lines from *path*; returns how many. Raises ``PurgeRefused`` (file untouched) for a
    non-regular file or one that changed meanwhile. Idempotent. Call ONLY from the executor."""
    return _rewrite(path, _handlers_for(path))


@dataclass
class PurgeReport:
    """What a purge did: names and counts only."""

    files: list[FileMatch] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _purge_one(path: Path, report: PurgeReport) -> None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            report.skipped.append(f"{path.name}: too large")
        elif (dropped := purge_log_file(path)) > 0:
            report.files.append(FileMatch(path.name, dropped))
    except OSError as exc:
        logger.error("Env-override purge of %s failed: %s", path.name, type(exc).__name__)
        report.failed.append(path.name)


def purge_all(logs_dir: Path | None = None) -> PurgeReport:
    """Re-scan the allowed set and purge each file; one file's failure never stops the rest. Executor only."""
    found = candidate_files(logs_dir)
    report = PurgeReport(skipped=list(found.skipped))
    for path in found.files:
        _purge_one(path, report)
    return report
