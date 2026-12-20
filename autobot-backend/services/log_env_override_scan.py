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

Concurrency: the source is opened ``O_NOFOLLOW`` and its identity comes from ``fstat`` on that descriptor. The copy
to a temp file takes no lock. Only the commit takes every matching in-process handler's lock: it refuses a rotated
or truncated file, copies the bytes appended since the read (same filter state), refuses if another process
appended meanwhile, restores mode and (where permitted) owner and group, then ``os.replace``s and resets the
streams. A file that cannot be committed is left untouched and reported as failed. ANOTHER PROCESS appending in the
instant before the swap loses that record, so run the purge when no second process writes the log. Lines are read
in chunks of at most ``MAX_LINE_CHARS``; a chunk that ends without a newline continues the same line, so scan and
purge agree and a huge line is never held whole.

Nothing here logs, returns or stores a matched line: results carry file names and counts only. The purge is not
reachable except from ``services.log_env_override_purge_action``, which runs only after a human approves (#17038).
"""

from __future__ import annotations

import errno
import fcntl
import logging
import os
import re
import stat
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

from autobot_shared.env_registry import REGISTRY
from autobot_shared.env_utils import env_int
from autobot_shared.log_dir import resolve_logs_dir
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def _registered_int(name: str) -> int:
    """The env value of a registered ``AUTOBOT_*`` int, else its one registered default (bad value: warns)."""
    return env_int(name, REGISTRY[name].default)


#: At most this many files are scanned or purged in one pass; the rest are listed in ``skipped``.
MAX_FILES = _registered_int("AUTOBOT_LOG_ENV_PURGE_MAX_FILES")
#: A file larger than this is skipped and named, never half-processed.
MAX_FILE_BYTES = _registered_int("AUTOBOT_LOG_ENV_PURGE_MAX_FILE_BYTES")
#: Most untimestamped continuation lines dropped after one matched line.
MAX_CONTINUATION = _registered_int("AUTOBOT_LOG_ENV_PURGE_MAX_CONTINUATION")
#: Most characters read at once; an over-long line is handled in chunks that share one decision. The floor keeps
#: a whole line prefix inside the first chunk.
MAX_LINE_CHARS = max(256, _registered_int("AUTOBOT_LOG_ENV_PURGE_MAX_LINE_CHARS"))
_LISTING_CAP = 100
_TMP_SUFFIX = ".purge.tmp"
#: The advisory lock file, held for a whole purge. Neither ``_LOG_LIKE`` nor ``_STALE_TMP`` can match it, so it is
#: never scanned, purged or swept; it may stay in the logs directory.
_LOCK_NAME = ".purge.lock"
_PURGE_LOCK = threading.Lock()  # one purge per process; ``fcntl.flock`` on the lock file covers other processes
#: Our own temp name only: ``.<log name>.<8 random chars>.purge.tmp`` (``tempfile.mkstemp`` with that prefix).
_STALE_TMP = re.compile(r"^\.[A-Za-z0-9._-]+\.log(?:\.\d+)?\.[a-z0-9_]{8}\.purge\.tmp$")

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


class _Filter:
    """Decides, chunk by chunk, which lines to drop. State carries across calls, so a copy that resumes at the
    appended tail continues the same line and the same continuation run. A chunk that does not end in a newline
    is the head of an over-long line (``MAX_LINE_CHARS``): the rest of that line shares its decision."""

    def __init__(self) -> None:
        self._run: int | None = None  # continuation lines dropped since the match; None when not in a match
        self._at_start = True
        self._drop = False
        self.dropped = 0

    def _classify(self, line: str) -> bool:
        if OLD_LINE.match(line):
            self._run = 0
        elif self._run is not None and self._run < MAX_CONTINUATION and not _RECORD_START.match(line):
            self._run += 1
        else:
            self._run = None
        return self._run is not None

    def decide(self, chunk: str) -> bool:
        """True when *chunk* is to be dropped."""
        if self._at_start:
            self._drop = self._classify(chunk)
            self.dropped += self._drop
        self._at_start = chunk.endswith("\n")
        return self._drop


def classify(lines: Iterable[str]) -> Iterator[tuple[str, bool]]:
    """Yield ``(line, drop)``: a matched line, and up to ``MAX_CONTINUATION`` non-record lines after it, drop."""
    flt = _Filter()
    for line in lines:
        yield line, flt.decide(line)


def _copy(src, out, flt: _Filter, budget: int | None = None) -> None:
    """Copy what is left of *src* to *out* minus dropped lines, reading at most ``MAX_LINE_CHARS`` at a time.
    With a *budget* (bytes), reading more than that raises ``PurgeRefused`` and the caller leaves the file alone."""
    used = 0
    while chunk := src.readline(MAX_LINE_CHARS):
        used += len(chunk.encode("utf-8", "surrogateescape"))
        if budget is not None and used > budget:
            raise PurgeRefused(errno.EFBIG, "the appended tail is larger than the file-size cap; left untouched")
        if not flt.decide(chunk):
            out.write(chunk)


def _open_source(path: Path) -> tuple[int, os.stat_result]:
    """Open *path* read-only without following a symlink; refuse anything that is not a regular file."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise PurgeRefused(errno.EINVAL, "not a regular file")
    return fd, info


def _text(fd: int, mode: str):
    return os.fdopen(fd, mode, encoding="utf-8", errors="surrogateescape", newline="\n")


def count_dropped(path: Path) -> int:
    """How many lines of *path* a purge would drop (same filter, same line bound). Text is never kept or logged."""
    fd, _info = _open_source(path)
    flt = _Filter()
    with _text(fd, "r") as src:
        while chunk := src.readline(MAX_LINE_CHARS):
            flt.decide(chunk)
    return flt.dropped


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


@dataclass
class _Job:
    """One file's rewrite: the open source and temp, the filter state and the stamp taken at open."""

    path: Path
    tmp: str
    src: object
    out: object
    flt: _Filter
    first: os.stat_result
    notes: list[str]


def _stable_tail(job: _Job) -> None:
    """Under the locks: refuse a rotated or truncated file, copy what was appended since the read, and refuse
    if another process appended while doing it. In-process writers are held off by the locks."""
    fd = job.src.fileno()
    now, at = os.fstat(fd), os.stat(job.path, follow_symlinks=False)
    if (at.st_dev, at.st_ino) != (job.first.st_dev, job.first.st_ino) or now.st_size < job.first.st_size:
        raise PurgeRefused(errno.EBUSY, "rotated or truncated while being rewritten; left untouched")
    _copy(job.src, job.out, job.flt, max(0, MAX_FILE_BYTES - job.first.st_size))
    job.out.flush()
    os.fsync(job.out.fileno())
    if os.fstat(fd).st_size != now.st_size:
        raise PurgeRefused(errno.EBUSY, "another writer appended during the swap; left untouched")


def _restore_identity(job: _Job) -> None:
    """Give the temp file the original mode, and owner and group where permitted; a refusal is recorded."""
    fd = job.out.fileno()
    os.fchmod(fd, stat.S_IMODE(job.first.st_mode))
    try:
        os.fchown(fd, job.first.st_uid, job.first.st_gid)
    except PermissionError:
        job.notes.append(f"{job.path.name}: owner and group not restored (permission denied)")


def _commit(job: _Job, handlers: list[logging.FileHandler]) -> None:
    """Under every handler's lock: copy the appended tail, restore identity, replace, reset the streams."""
    for h in handlers:
        h.acquire()
    try:
        for h in handlers:
            h.flush()
        _stable_tail(job)
        _restore_identity(job)
        os.replace(job.tmp, job.path)
        for h in handlers:
            if h.stream is not None:
                h.stream.close()
                h.stream = None  # the handler reopens the new file at its next record
    finally:
        for h in handlers:
            h.release()


def _filter_and_commit(job: _Job, handlers: list[logging.FileHandler]) -> int:
    """The lock-free copy; then, only when something is dropped, the locked commit. Returns the dropped count."""
    _copy(job.src, job.out, job.flt)
    if job.flt.dropped:
        _commit(job, handlers)
    return job.flt.dropped


def _rewrite(path: Path, handlers: list[logging.FileHandler], notes: list[str]) -> int:
    """Atomic rewrite: temp file in the same directory, identity from the read descriptor, ``os.replace``."""
    tmp_fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=_TMP_SUFFIX)
    try:
        try:
            src_fd, info = _open_source(path)
        except BaseException:
            os.close(tmp_fd)
            raise
        with _text(src_fd, "r") as src, _text(tmp_fd, "w") as out:
            return _filter_and_commit(_Job(path, tmp, src, out, _Filter(), info, notes), handlers)
    finally:
        Path(tmp).unlink(missing_ok=True)


def purge_log_file(path: Path, notes: list[str] | None = None) -> int:
    """Drop the old-shape lines from *path*; returns how many. Raises ``PurgeRefused`` (file untouched) for a
    non-regular file or one that changed meanwhile; limitations (owner not restored) are added to *notes*.
    Idempotent. Call ONLY from the executor."""
    return _rewrite(path, _handlers_for(path), notes if notes is not None else [])


@dataclass
class PurgeReport:
    """What a purge did: names and counts only."""

    files: list[FileMatch] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    swept: list[str] = field(default_factory=list)


def sweep_stale_temps(root: Path, report: PurgeReport) -> None:
    """Remove the temp files a killed earlier run of this action left in *root*: only our exact temp-name
    pattern, regular non-symlink files, each removal reported in ``report.swept``. Executor only."""
    if not root.is_dir():
        return
    for path in sorted(root.iterdir())[: _LISTING_CAP * 10]:
        if not _STALE_TMP.match(path.name) or path.is_symlink() or not path.is_file():
            continue
        try:
            path.unlink()
            report.swept.append(path.name)
        except OSError as exc:
            report.notes.append(f"{path.name}: stale temp file not removed ({type(exc).__name__})")


def _purge_one(path: Path, report: PurgeReport) -> None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            report.skipped.append(f"{path.name}: too large")
        elif (dropped := purge_log_file(path, report.notes)) > 0:
            report.files.append(FileMatch(path.name, dropped))
    except OSError as exc:
        logger.error("Env-override purge of %s failed: %s", path.name, type(exc).__name__)
        report.failed.append(path.name)


def _flock_dir(root: Path) -> int | None:
    """Take the exclusive, non-blocking advisory lock on the logs directory's lock file; the descriptor to keep
    open (closing it releases the lock). ``None`` when there is no logs directory yet, so nothing to purge."""
    if not root.is_dir():
        return None
    fd = os.open(root / _LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise PurgeRefused(errno.EBUSY, "a purge is already running in another process") from None
    return fd


@contextmanager
def _exclusive_purge(root: Path):
    """Hold the process lock and the directory flock for a whole purge, or raise ``PurgeRefused`` touching nothing."""
    if not _PURGE_LOCK.acquire(blocking=False):
        raise PurgeRefused(errno.EBUSY, "a purge is already running")
    fd = None
    try:
        fd = _flock_dir(root)
        yield
    finally:
        if fd is not None:
            os.close(fd)
        _PURGE_LOCK.release()


def purge_all(logs_dir: Path | None = None) -> PurgeReport:
    """Sweep stale temps, re-scan the allowed set and purge each file; one file's failure never stops the rest.
    Only one purge runs at a time (process lock + directory flock), and the sweep runs only while both are held.
    A second caller gets ``PurgeRefused`` and no file is touched. Executor only."""
    root = logs_dir or resolve_logs_dir()
    with _exclusive_purge(root):
        found = candidate_files(root)
        report = PurgeReport(skipped=list(found.skipped))
        sweep_stale_temps(root, report)
        for path in found.files:
            _purge_one(path, report)
    return report
