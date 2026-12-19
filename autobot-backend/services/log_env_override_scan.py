# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Find and drop the log lines that captured environment-override VALUES (#23456, #23427, #17038).

Before #23427 ``config.loader`` logged ``Applied environment override: <VAR> = <value>``; a mapped variable can
carry a secret, so those lines hold it. Since #23427 the line reads ``<VAR> -> <config path>`` and is kept.

Scope: every ``*.log`` and ``*.log.<N>`` directly in the logs directory (``resolve_logs_dir()``), never a symlink and
never below it. ``*.gz`` archives and ``backup/`` copies are out of scope here and only LISTED by name; purging them
is #23494. A continuation line (one that does not start with a timestamp) directly after a matched line is part of
the same multi-line value and is dropped with it.

Nothing here logs, returns or stores a matched line: results carry file names and counts only. The purge is not
reachable except from ``services.log_env_override_purge_action``, which runs only after a human approves (#17038).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

from autobot_shared.log_dir import resolve_logs_dir
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: At most this many files are scanned or purged in one pass.
MAX_FILES = int(os.getenv("AUTOBOT_LOG_ENV_PURGE_MAX_FILES", "50"))
#: A file larger than this is skipped and named, never half-processed.
MAX_FILE_BYTES = int(os.getenv("AUTOBOT_LOG_ENV_PURGE_MAX_FILE_BYTES", str(1024**3)))
_LISTING_CAP = 100

#: The pre-#23427 shape only: logger ``config.loader``, INFO, a plain variable name, then `` = `` (not `` -> ``).
OLD_LINE = re.compile(r"^.{0,64}? - (?:[\w.]+\.)?config\.loader - INFO - Applied environment override: [A-Za-z_]\w* = ")
_TIMESTAMPED = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d")
_LOG_NAME = re.compile(r"^[^/\\]+\.log(?:\.\d+)?$")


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


def classify(lines: Iterable[str]) -> Iterator[tuple[str, bool]]:
    """Yield ``(line, drop)``: a matched line, and the untimestamped lines right after it, are dropped."""
    in_match = False
    for line in lines:
        if OLD_LINE.match(line):
            in_match = True
        elif not (in_match and not _TIMESTAMPED.match(line)):
            in_match = False
        yield line, in_match


def _open_text(path: Path):
    return open(path, "r", encoding="utf-8", errors="surrogateescape", newline="")


def count_dropped(path: Path) -> int:
    """How many lines of *path* a purge would drop. Reads only; text is never kept or logged."""
    with _open_text(path) as src:
        return sum(1 for _line, drop in classify(src) if drop)


def candidate_files(logs_dir: Path | None = None) -> list[Path]:
    """Regular, non-symlink ``*.log`` / ``*.log.N`` files directly in the logs dir, sorted, capped."""
    root = logs_dir or resolve_logs_dir()
    if not root.is_dir():
        return []
    found = [p for p in root.iterdir() if _LOG_NAME.match(p.name) and p.is_file() and not p.is_symlink()]
    return sorted(found)[:MAX_FILES]


def out_of_scope_names(logs_dir: Path | None = None) -> list[str]:
    """Names of ``*.gz`` archives and ``backup/`` log copies: listed, never touched (#23494)."""
    root = logs_dir or resolve_logs_dir()
    names = [p.name for p in root.glob("*.gz")] if root.is_dir() else []
    backup = root / "backup"
    if backup.is_dir() and not backup.is_symlink():
        names += [f"backup/{p.name}" for p in backup.iterdir() if p.is_file() and not p.is_symlink()]
    return sorted(names)[:_LISTING_CAP]


def scan_log_files(logs_dir: Path | None = None) -> ScanResult:
    """Counts per file with at least one match; oversize files named in ``skipped``. Reads only."""
    result = ScanResult(out_of_scope=out_of_scope_names(logs_dir))
    for path in candidate_files(logs_dir):
        if path.stat().st_size > MAX_FILE_BYTES:
            result.skipped.append(path.name)
        elif (dropped := count_dropped(path)) > 0:
            result.files.append(FileMatch(path.name, dropped))
    logger.info("Env-override log scan: %d file(s) hold matches, %d line(s)", len(result.files), result.total)
    return result


def _handlers_for(path: Path) -> list[logging.FileHandler]:
    """Every live file handler writing to *path*, from the root and every named logger."""
    named = (x for x in logging.Logger.manager.loggerDict.values() if isinstance(x, logging.Logger))
    loggers = [logging.getLogger(), *named]
    seen: dict[int, logging.FileHandler] = {}
    for lg in loggers:
        for h in lg.handlers:
            if isinstance(h, logging.FileHandler) and Path(h.baseFilename) == path:
                seen[id(h)] = h
    return list(seen.values())


def _write_filtered(path: Path, fd: int, tmp: str) -> int:
    """Copy *path* minus dropped lines to the open temp *fd*; returns the dropped count."""
    dropped = 0
    with _open_text(path) as src, os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as out:
        for line, drop in classify(src):
            if drop:
                dropped += 1
            else:
                out.write(line)
        out.flush()
        os.fsync(out.fileno())
    return dropped


def _rewrite(path: Path) -> int:
    """Atomic rewrite: temp file in the same directory, mode copied, ``os.replace``. 0 leaves *path* untouched."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".purge.tmp")
    try:
        dropped = _write_filtered(path, fd, tmp)
        if dropped:
            shutil.copymode(path, tmp)
            os.replace(tmp, path)
        return dropped
    finally:
        Path(tmp).unlink(missing_ok=True)


def purge_log_file(path: Path) -> int:
    """Drop the old-shape lines from *path*; returns how many. Holds each handler's lock and closes its stream
    so the handler reopens the new file at the next record (no restart). Idempotent. Call ONLY from the executor."""
    handlers = _handlers_for(path)
    for h in handlers:
        h.acquire()
    try:
        for h in handlers:
            if h.stream is not None:
                h.flush()
                h.stream.close()
                h.stream = None
        return _rewrite(path)
    finally:
        for h in handlers:
            h.release()


@dataclass
class PurgeReport:
    """What a purge did: names and counts only."""

    files: list[FileMatch] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def purge_all(logs_dir: Path | None = None) -> PurgeReport:
    """Re-scan the allowed set and purge each file; one file's failure never stops the rest. Executor only."""
    report = PurgeReport()
    for path in candidate_files(logs_dir):
        if path.stat().st_size > MAX_FILE_BYTES:
            report.skipped.append(path.name)
            continue
        try:
            if (dropped := purge_log_file(path)) > 0:
                report.files.append(FileMatch(path.name, dropped))
        except OSError as exc:
            logger.error("Env-override purge of %s failed: %s", path.name, type(exc).__name__)
            report.failed.append(path.name)
    return report
