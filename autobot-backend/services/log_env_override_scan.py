# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Find and drop the log lines that captured environment-override VALUES (#23456, #23427, #17038).

Before #23427 ``config.loader`` logged ``Applied environment override: <VAR> = <value>``; a mapped variable can
carry a secret, so those lines hold it. Since #23427 the line reads ``<VAR> -> <config path>`` and is kept.

Scope: ROTATED logs only, i.e. ``*.log.<N>`` directly in the logs directory (``resolve_logs_dir()``) whose name is
only ``[A-Za-z0-9._-]``, never a symlink or non-regular file, never below the directory. A LIVE ``*.log`` is never
rewritten: the backend runs several workers and systemd holds ``backend.log`` open in append mode, so a swapped file
would leave every other writer appending to the unlinked old one (hence ``copytruncate`` in the logrotate
template). It is listed in ``skipped`` as "live log, purge after rotation", and a request can be re-proposed after
the next rotation. ``*.gz`` archives and ``backup/`` copies are out of scope and only LISTED by name (#23494). Files
beyond the file cap, over the size cap or with an unsafe name are reported in ``skipped`` with a reason (an unsafe
name is counted, never echoed). A continuation line (not record-shaped) directly after a matched line is part of
the same multi-line value and is dropped with it, up to a cap, so a stray run can never swallow a log.

Concurrency: a rotated file is never legitimately written. The source is opened ``O_NOFOLLOW``; its stamp (device,
inode, size, mtime_ns) is taken from ``fstat`` on that descriptor; every read, in the scan and in the purge, stops
at the stamped size. Immediately before ``os.replace`` the descriptor AND the path must still carry exactly that
stamp, else the file is left untouched and reported as failed (this also catches truncation followed by regrowth,
through the mtime). The one residual: a logrotate rename landing in the microseconds between that check and the
``os.replace``. Lines are read in chunks of at most ``MAX_LINE_CHARS``; a chunk that ends without a newline
continues the same line, so scan and purge agree and a huge line is never held whole.

Nothing here logs, returns or stores a matched line: results carry file names and counts only. The purge is not
reachable except from ``services.log_env_override_purge_action``, which runs only after a human approves (#17038).
"""

from __future__ import annotations

import errno
import fcntl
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
_STALE_TMP = re.compile(r"\.[A-Za-z0-9._-]+\.log(?:\.[0-9]+)?\.[a-z0-9_]{8}\.purge\.tmp")  # fullmatch only

#: The pre-#23427 shape only: logger ``config.loader``, INFO, a plain variable name, then `` = `` (not `` -> ``).
OLD_LINE = re.compile(r"^.{0,64}? - (?:[\w.]+\.)?config\.loader - INFO - Applied environment override: [A-Za-z_]\w* = ")
#: A line that starts a new record: ISO timestamp, a ``<date> <time> - <logger> - LEVEL - `` shape (any date
#: format), or a uvicorn-style ``LEVEL:`` prefix. Never a continuation of the previous value.
_RECORD_START = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}[ T]\d"
    r"|\S+ \S+ - [\w.]+ - (?:DEBUG|INFO|WARNING|ERROR|CRITICAL) - "
    r"|(?:DEBUG|INFO|WARNING|ERROR|CRITICAL):)"
)
# All three are used with ``fullmatch``: ``$`` would let "name\n" pass, so no anchors are needed.
_LOG_LIKE = re.compile(r".*\.log(?:\.[0-9]+)?", re.DOTALL)
_SAFE_NAME = re.compile(r"[A-Za-z0-9._-]+")
_ROTATED = re.compile(r"[A-Za-z0-9._-]+\.log\.[0-9]+")


class PurgeRefused(OSError):
    """The file is not a regular file, or it changed while being rewritten: it is left untouched."""


@dataclass(frozen=True)
class FileMatch:
    """One file and how many lines (matched plus continuation) would be or were dropped. No text."""

    name: str
    matches: int


@dataclass
class LogScanResult:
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


class _Reader:
    """Reads a text file in chunks of at most ``MAX_LINE_CHARS``, and never past *limit* bytes (the stamped size).
    ``overrun`` is set when the file held more than that."""

    def __init__(self, src, limit: int) -> None:
        self._src, self._limit = src, limit
        self.used = 0
        self.overrun = False

    def __iter__(self) -> Iterator[str]:
        while chunk := self._src.readline(MAX_LINE_CHARS):
            self.used += len(chunk.encode("utf-8", "surrogateescape"))
            if self.used > self._limit:
                self.overrun = True
                return
            yield chunk


def _copy(src, out, flt: _Filter, limit: int) -> None:
    """Copy *src* to *out* minus dropped lines, reading at most *limit* bytes. More bytes than that means the file
    changed after it was stamped: refuse, and the caller leaves it untouched."""
    reader = _Reader(src, limit)
    for chunk in reader:
        if not flt.decide(chunk):
            out.write(chunk)
    if reader.overrun:
        raise PurgeRefused(errno.EBUSY, "grew while being read; left untouched")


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
    """How many lines of *path* a purge would drop (same filter, same line bound, stopping at the stamped size)."""
    fd, info = _open_source(path)
    flt = _Filter()
    with _text(fd, "r") as src:
        for chunk in _Reader(src, info.st_size):
            flt.decide(chunk)
    return flt.dropped


def candidate_files(logs_dir: Path | None = None) -> Candidates:
    """Safe-named regular, non-symlink ROTATED ``*.log.N`` files directly in the logs dir, sorted, capped. A live
    ``*.log`` is listed in ``skipped``, never returned."""
    root = logs_dir or resolve_logs_dir()
    found = Candidates()
    if not root.is_dir():
        return found
    names = sorted(p for p in root.iterdir() if _LOG_LIKE.fullmatch(p.name) and p.is_file() and not p.is_symlink())
    safe = [p for p in names if _SAFE_NAME.fullmatch(p.name)]
    live = [p for p in safe if not _ROTATED.fullmatch(p.name)]
    rotated = [p for p in safe if _ROTATED.fullmatch(p.name)]
    if len(safe) < len(names):
        found.skipped.append(f"{len(names) - len(safe)} file(s): unsafe name")
    found.skipped += [f"{p.name}: live log, purge after rotation" for p in live[:_LISTING_CAP]]
    found.files = rotated[:MAX_FILES]
    found.skipped += [f"{p.name}: over the file limit" for p in rotated[MAX_FILES:_LISTING_CAP]]
    return found


def out_of_scope_names(logs_dir: Path | None = None) -> list[str]:
    """Safe names of ``*.gz`` archives and ``backup/`` log copies: listed, never touched (#23494)."""
    root = logs_dir or resolve_logs_dir()
    names = [p.name for p in root.glob("*.gz")] if root.is_dir() else []
    backup = root / "backup"
    if backup.is_dir() and not backup.is_symlink():
        names += [f"backup/{p.name}" for p in backup.iterdir() if p.is_file() and not p.is_symlink()]
    return sorted(n for n in names if _SAFE_NAME.fullmatch(n.rsplit("/", 1)[-1]))[:_LISTING_CAP]


def _scan_one(path: Path, result: LogScanResult) -> None:
    """Add *path* to *result*: oversize and unreadable files go to ``skipped`` with a reason."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            result.skipped.append(f"{path.name}: too large")
        elif (dropped := count_dropped(path)) > 0:
            result.files.append(FileMatch(path.name, dropped))
    except OSError as exc:
        result.skipped.append(f"{path.name}: unreadable ({type(exc).__name__})")


def scan_log_files(logs_dir: Path | None = None) -> LogScanResult:
    """Counts per file with at least one match; the rest named in ``skipped``. Reads only."""
    found = candidate_files(logs_dir)
    result = LogScanResult(skipped=list(found.skipped), out_of_scope=out_of_scope_names(logs_dir))
    for path in found.files:
        _scan_one(path, result)
    logger.info("Env-override log scan: %d file(s) hold matches, %d line(s)", len(result.files), result.total)
    return result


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


def _stamp(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _restore_identity(job: _Job) -> None:
    """Give the temp file the original mode, and owner and group where permitted; a refusal is recorded."""
    fd = job.out.fileno()
    os.fchmod(fd, stat.S_IMODE(job.first.st_mode))
    try:
        os.fchown(fd, job.first.st_uid, job.first.st_gid)
    except PermissionError:
        job.notes.append(f"{job.path.name}: owner and group not restored (permission denied)")


def _commit(job: _Job) -> None:
    """Immediately before the swap: the descriptor and the path must both still carry the stamp taken at open.
    The one residual is a rotation rename landing between this check and ``os.replace``."""
    path_now = os.stat(job.path, follow_symlinks=False)
    if _stamp(os.fstat(job.src.fileno())) != _stamp(job.first) or _stamp(path_now) != _stamp(job.first):
        raise PurgeRefused(errno.EBUSY, "changed while being rewritten; left untouched")
    os.replace(job.tmp, job.path)


def _filter_and_commit(job: _Job) -> int:
    """Copy within the stamped size; only when something is dropped, make the temp durable and swap it in."""
    _copy(job.src, job.out, job.flt, job.first.st_size)
    if job.flt.dropped:
        job.out.flush()
        os.fsync(job.out.fileno())
        _restore_identity(job)
        _commit(job)
    return job.flt.dropped


def _rewrite(path: Path, notes: list[str]) -> int:
    """Atomic rewrite: temp file in the same directory, identity from the read descriptor, ``os.replace``."""
    tmp_fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=_TMP_SUFFIX)
    try:
        try:
            src_fd, info = _open_source(path)
        except BaseException:
            os.close(tmp_fd)
            raise
        with _text(src_fd, "r") as src, _text(tmp_fd, "w") as out:
            return _filter_and_commit(_Job(path, tmp, src, out, _Filter(), info, notes))
    finally:
        Path(tmp).unlink(missing_ok=True)


def purge_log_file(path: Path, notes: list[str] | None = None) -> int:
    """Drop the old-shape lines from the ROTATED log *path*; returns how many. A live ``*.log`` is refused. Raises
    ``PurgeRefused`` (file untouched) for a non-regular file or one that changed meanwhile; limitations (owner not
    restored) are added to *notes*. Idempotent. Call ONLY from the executor."""
    if not _ROTATED.fullmatch(path.name):
        raise PurgeRefused(errno.EPERM, "a live log is never rewritten")
    return _rewrite(path, notes if notes is not None else [])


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
        if not _STALE_TMP.fullmatch(path.name) or path.is_symlink() or not path.is_file():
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
