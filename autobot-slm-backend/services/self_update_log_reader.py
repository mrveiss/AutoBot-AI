# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Post-hoc completion verdict for the last self-update run (#12776).

``SELF_UPDATE_LOG_PATH`` was write-only: the executor wrote it and nothing ever
read it back. That is precisely why #12596 stayed invisible across two fix
attempts — the detached run died at the end of Play 1, Plays 2/3 never executed,
and the SLM still reported a successful update. The evidence needed to catch it
was sitting in a log nobody parsed.

A post-hoc reader is structurally required rather than an in-process assertion:
on the self-update path this backend is **restarted mid-run by design**, so the
process that launched the playbook is gone before the playbook finishes.
Completion can only be judged after the fact, on a later start.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import redact_content, redact_text

logger = get_logger(__name__)

# Ansible emits "PLAY [name] ****" per play and one "PLAY RECAP" at the end.
# A run that produced no RECAP did not finish, whatever else it logged.
_PLAY_HEADER = re.compile(r"^PLAY \[(?P<name>[^\]]*)\]", re.MULTILINE)
_NODES_OFFLINE = re.compile(r"NODES OFFLINE AFTER UPDATE:\s+(\d+)\s+of\s+(\d+)")  # #20250: update-all-nodes.yml
_PLAY_RECAP = re.compile(r"^PLAY RECAP", re.MULTILINE)
TASK_LINE = re.compile(r"^TASK \[(?P<name>.*?)\] \*+\s*$", re.MULTILINE)
# What a failure can belong to: a handler (a service restart, say) fails under its own header, not a TASK one.
STEP_LINE = re.compile(r"^(?:TASK|RUNNING HANDLER) \[(?P<name>.*?)\] \*+\s*$", re.MULTILINE)
# RECAP lines look like: host : ok=12 changed=3 unreachable=0 failed=0 skipped=1
_RECAP_COUNTS = re.compile(r"\b(?P<key>failed|unreachable)=(?P<count>\d+)")
#: A failed task (`fatal: [host]: FAILED! => {...}`) or one failed item of a loop (`failed: [host] (item=x) => {...}`).
#: The record is JSON on one line; an `assert` prints it over several, closed by a `}` at the line start.
_FAILURE_LINE = re.compile(
    r"^(?:fatal|failed): \[(?P<host>[^\]]+)\](?:: FAILED!| (?P<item>\(item=.*?\))) => "
    r"(?P<detail>\{\n(?: .*\n)*\}|.*)$",
    re.MULTILINE,
)
_IGNORED = "...ignoring"  # the callback's own line under a failure that `ignore_errors` let pass

# Read a bounded tail: these logs can be large, and everything the verdict needs
# (play headers and the recap) is cheap to find without holding the whole file.
MAX_LOG_BYTES = 512 * 1024

# #13125: logrotate rotates /var/log/autobot/*.log daily with ``copytruncate``
# (roles/common/templates/autobot-logrotate.j2) — mandatory for the append: units
# that hold their fd open. It copies the file aside and truncates the original to
# zero bytes, so from the 01:00 rotation until the next self-update runs, the
# live log EXISTS and is EMPTY.
#
# The reader distinguished missing from present but not present-but-empty, so an
# empty log reached the parse path, found zero play headers, and produced "the
# run was cut short; later plays did not execute" — on a deployment whose last
# self-update finished normally. For most of every day, on every node. It was
# discounted as noise once before the cause was found, which is the real damage:
# a detector that cries wolf daily teaches everyone to ignore that whole class of
# alert.
#
# Suppressing to "nothing to say" would fix the false positive and lose a true
# one — the last run's actual verdict is sitting in the rotation, and going
# silent all day is its own gap. So the rotation is read instead.
#
# That fallback is only SAFE because a started run stamps the log with
# ``SELF_UPDATE_RUN_HEADER`` (playbook_executor._write_fresh_log_file). The
# executor also truncates this file per run, so without the stamp "empty" would
# have two causes — rotation, and a run that started and emitted nothing (a
# systemd-run exec failure, or output diverted to the #12425 fallback path) —
# and reading the rotation would report the PREVIOUS run's clean verdict over a
# live failure. With the stamp, an empty live log means only "no run since the
# rotation", and a header-only log is a started run with no plays: degraded, as
# it should be.
#
# ``.1`` only: the stanza sets ``delaycompress``, so the most recent rotation is
# always the uncompressed ``.1`` (each cycle compresses the previous ``.1`` to
# ``.2.gz``). ``notifempty`` is load-bearing here too — it stops logrotate
# rotating an already-empty live log, so ``.1`` keeps holding the last real run
# instead of ageing into ``.2.gz`` on an idle node. That also means ``.1`` can be
# far older than a day, which is why the reason carries its mtime rather than
# implying "yesterday".
_ROTATED_SUFFIX = ".1"

# Kept in step with services.playbook_executor.SELF_UPDATE_RUN_HEADER. Not
# imported from it: that module pulls in ansible/inventory machinery this reader
# has no business loading on the status path, and the value is a log format both
# sides agree on. The pairing is pinned by a test.
_RUN_HEADER = "SELF-UPDATE RUN STARTED"

# #15522: the executor stamps that header with the run's start time, which is the
# only run identity this log carries. Parsing it is what lets a reader tell run N
# from run N-1 instead of replaying whichever verdict happens to be on disk.
_RUN_STARTED = re.compile(rf"^{re.escape(_RUN_HEADER)}\s+(?P<ts>\S+)", re.MULTILINE)


# #19770: a log with no PLAY RECAP means three different things.
STATE_NO_LOG = "no_log"
STATE_COMPLETE = "complete"
STATE_RUNNING = "running"
STATE_ENDED_WITHOUT_RECAP = "ended_without_recap"
STATE_UNKNOWN = "unknown"

# Last run each no-recap state was reported for, so a status endpoint polled
# every ~15 s says it once per run rather than once per poll (5,350 lines, #19770).
_reported_runs: dict[str, str] = {}


def _was_ignored(log_text: str, failure: re.Match[str], task_end: int) -> bool:
    """True when `ignore_errors` let it pass: said right after the record, or for a loop once all its items ran."""
    if failure.group("item"):
        return f"\n{_IGNORED}" in log_text[failure.end() : task_end]
    return log_text.startswith(f"\n{_IGNORED}", failure.end())


def _host_recap(log_text: str, host: str, start: int) -> re.Match[str] | None:
    """The host's next line in a play recap, which counts its failures without the ignored and rescued ones."""
    return re.compile(rf"^{re.escape(host)}\s+: ok=\d+.*\bfailed=(\d+)", re.MULTILINE).search(log_text, start)


def _real_failures(log_text: str, tasks: list[re.Match[str]]) -> Iterator[tuple[int, re.Match[str]]]:
    """Each failure that nothing handled, with the number of its task (-1 when the log names none) (#23661).

    A rescued failure looks like a real one. The recap tells them apart by count: a real failure ends the
    host's run, so of the host's failed tasks only the last ``failed=`` ones are real. Without a recap the
    run was cut, and every failure that was not ignored counts.
    """
    starts = [task.start() for task in tasks] + [len(log_text)]
    runs: dict[tuple[str, int], dict[int, re.Match[str]]] = {}
    counted: dict[tuple[str, int], int] = {}
    for failure in _FAILURE_LINE.finditer(log_text):
        number = bisect_right(starts, failure.start()) - 1
        if _was_ignored(log_text, failure, starts[number + 1]):
            continue
        host = failure.group("host").split(" -> ")[0]
        recap = _host_recap(log_text, host, failure.end())
        run = (host, recap.start() if recap else -1)
        runs.setdefault(run, {}).setdefault(number, failure)  # the items of one loop are one failed task
        if recap:
            counted[run] = int(recap.group(1))
    for run, failed in runs.items():
        yield from list(failed.items())[max(0, len(failed) - counted.get(run, len(failed))) :]


@dataclass
class SelfUpdateVerdict:
    """What the last self-update run actually did."""

    log_present: bool = False
    complete: bool = False
    plays_seen: list[str] = field(default_factory=list)
    failed_hosts: int = 0
    unreachable_hosts: int = 0
    reason: str | None = None
    #: #12959: set when a role-owned change is verifiably absent from this host.
    #: Independent of the log — a run can reach its recap cleanly and still
    #: deliver nothing, because the updater applies almost none of the roles.
    role_delivery_incomplete: bool = False
    #: #13125: the verdict was parsed from the rotated log because the live one
    #: had been truncated to zero bytes by logrotate. The verdict is real but
    #: describes a run from before the last rotation, so the reason says so.
    from_rotated_log: bool = False
    #: When that rotation was last written (ISO-8601 UTC). ``notifempty`` means
    #: an idle node's rotation is never superseded, so it can be far older than
    #: a day — the reason states the date instead of implying "yesterday".
    rotated_log_mtime: str | None = None
    #: #15522: the run-start timestamp stamped into the log by the executor, so a
    #: caller can tell WHICH run this verdict describes. ``None`` when the log
    #: carries no header (a pre-#12776 log, or the "nothing to say" verdicts).
    run_started_at: str | None = None
    #: #20250: nodes that hadn't reported back when the run finished waiting for them. A warning, not
    #: `degraded`: failing the self-update stage would stop Update All from reaching those very nodes.
    nodes_offline: int = 0
    nodes_total: int = 0
    #: #19770: whether the detached run's process is alive, as measured by the
    #: caller (see ``services.deploy_activity.read_deploy_activity``). ``None``
    #: means it could not be measured, which is NOT the same as "ended": a log
    #: with no recap is only "cut short" once the run is known to be gone.
    run_alive: bool | None = None

    @property
    def state(self) -> str:
        """``complete``, ``running``, ``ended_without_recap``, ``unknown`` or ``no_log``."""
        if not self.log_present:
            return STATE_NO_LOG
        if self.complete:
            return STATE_COMPLETE
        if self.run_alive is True:
            return STATE_RUNNING
        if self.run_alive is False:
            return STATE_ENDED_WITHOUT_RECAP
        return STATE_UNKNOWN

    last_task: str | None = None  # #20254: raw from the log; a caller showing it redacts it
    failed_task: str | None = None  # #15522: the first task that failed, raw like last_task

    @property
    def degraded(self) -> bool:
        """True when the run cannot be treated as a successful update.

        A missing log is NOT degraded: a box that has never self-updated has
        nothing to report, and flagging that would cry wolf on every fresh
        install. Undelivered role-owned changes ARE degraded regardless of the
        log, since that is the failure the log cannot see (#12959).
        """
        if self.role_delivery_incomplete:
            return True
        if not self.log_present:
            return False
        return not self.complete or self.failed_hosts > 0 or self.unreachable_hosts > 0


def _read_tail(path: Path, max_bytes: int = MAX_LOG_BYTES) -> str | None:
    """Return the last *max_bytes* of *path*, or None when it cannot be read."""
    try:
        size = path.stat().st_size
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                fh.readline()  # discard the partial line the seek landed in
            return fh.read()
    except (OSError, ValueError) as exc:
        logger.warning("self-update log unreadable at %s: %s", path, exc)
        return None


@dataclass
class _LogSource:
    """Which log the verdict came from, and whether it could be read at all."""

    text: str | None = None
    from_rotated: bool = False
    rotated_age: str | None = None
    unreadable: bool = False


def _rotated_path(log_path: Path) -> Path:
    return log_path.with_name(log_path.name + _ROTATED_SUFFIX)


def _read_log_text(log_path: Path) -> _LogSource:
    """Return the newest log that actually describes a run.

    Prefers the live log. When logrotate's ``copytruncate`` has emptied it
    (#13125) the most recent rotation is read instead, so the verdict keeps
    describing the last real run rather than going blank until the next one.

    ``text=None`` with ``unreadable=False`` is the genuine "nothing to say" case,
    which is NOT a failure (see :attr:`SelfUpdateVerdict.degraded`).
    """
    if log_path.exists():
        text = _read_tail(log_path)
        if text is None:
            # A log that is a directory, or one this process cannot read, is a
            # broken deployment — reported as its own thing rather than folded
            # into "no log yet", which would look like a fresh box.
            return _LogSource(unreadable=True)
        if text.strip():
            return _LogSource(text=text)

    rotated = _rotated_path(log_path)
    rotated_text = _read_tail(rotated) if rotated.exists() else None
    if rotated_text and rotated_text.strip():
        logger.info(
            "self-update log %s is empty (logrotate copytruncate) — reading %s instead (#13125)",
            log_path,
            rotated,
        )
        return _LogSource(text=rotated_text, from_rotated=True, rotated_age=_mtime_iso(rotated))

    return _LogSource()


def _mtime_iso(path: Path) -> str | None:
    """UTC mtime of *path* as an ISO-8601 string, or None if unavailable.

    The rotation can be far older than a day (``notifempty`` skips an idle
    node's empty log), so the verdict states when it is from rather than letting
    "rotated away" imply yesterday.
    """
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
    except OSError:
        return None


def _run_started_at(text: str) -> str | None:
    """The run-start timestamp stamped into *text*, or None when unstamped."""
    match = _RUN_STARTED.search(text)
    return match.group("ts") if match else None


def _run_is_at_or_after(run_started_at: str | None, not_before: str | None) -> bool:
    """Whether the logged run is the one *not_before* is asking about.

    Unbound callers (*not_before* is None) accept any run. A bound caller
    rejects an unstamped or unparseable log outright: "I cannot tell which run
    this is" must read as no answer, never as this run's answer.
    """
    if not_before is None:
        return True
    try:
        started = datetime.fromisoformat(run_started_at or "")
        fired = datetime.fromisoformat(not_before)
    except (TypeError, ValueError):
        return False
    started = started if started.tzinfo else started.replace(tzinfo=timezone.utc)
    fired = fired if fired.tzinfo else fired.replace(tzinfo=timezone.utc)
    return started >= fired


def _first_failed_task(text: str) -> str | None:
    """The name of the task or handler that failed first, or None when the log does not name one."""
    tasks = list(STEP_LINE.finditer(text))
    found = min(_real_failures(text, tasks), key=lambda real: real[1].start(), default=None)
    return tasks[found[0]].group("name") if found and found[0] >= 0 else None


def read_self_update_verdict(
    log_path: Path, not_before: str | None = None, run_alive: bool | None = None
) -> SelfUpdateVerdict:
    """Parse *log_path* and report whether the last self-update run completed.

    Never raises: a status endpoint must not fail because a log is missing or
    malformed. A log that is missing, or empty on both the live and rotated
    paths, yields ``log_present=False``, which is treated as "nothing to say"
    rather than as a failure.

    *not_before* binds the answer to a run identity (#15522). Pass the ISO-8601
    time a run was fired and the log is only believed when its own run-start
    stamp is at or after that: an older run's verdict is reported as "no result
    yet" instead. A stale verdict is worse than none here, because it is
    indistinguishable from a fresh one — that is what made an operator attribute
    a previous run's failure to the run they had just triggered.

    *run_alive* (#19770) is whether the detached run's process is still alive, as
    measured by the caller. A log with no recap is "running" when True, "did not
    finish" only when False, and "unknown" when ``None`` (not measured) — never
    "cut short" on a signal that could not measure.
    """
    source = _read_log_text(log_path)
    if source.unreadable:
        # Path-free on purpose: this string reaches an API response, and an
        # internal filesystem path does not belong in one.
        return SelfUpdateVerdict(reason="self-update log unreadable")
    if source.text is None:
        # #13125: an empty live log with no usable rotation is the same
        # situation as no log at all — a box that has nothing to report. It was
        # previously parsed as zero plays and reported as a run cut short.
        return SelfUpdateVerdict(reason="no self-update log yet")

    text = source.text
    from_rotated = source.from_rotated
    run_started_at = _run_started_at(text)
    if not _run_is_at_or_after(run_started_at, not_before):
        return SelfUpdateVerdict(reason="no self-update result for this run yet", run_started_at=run_started_at)
    plays = _PLAY_HEADER.findall(text)
    has_recap = bool(_PLAY_RECAP.search(text))

    failed = unreachable = 0
    if has_recap:
        recap = text[text.rindex("PLAY RECAP") :]
        for m in _RECAP_COUNTS.finditer(recap):
            if m.group("key") == "failed":
                failed += int(m.group("count"))
            else:
                unreachable += int(m.group("count"))

    offline = _NODES_OFFLINE.findall(text)
    nodes_offline, nodes_total = (int(offline[-1][0]), int(offline[-1][1])) if offline else (0, 0)
    tasks = list(TASK_LINE.finditer(text))
    verdict = SelfUpdateVerdict(
        failed_task=_first_failed_task(text) if failed else None,
        nodes_offline=nodes_offline,
        nodes_total=nodes_total,
        log_present=True,
        complete=has_recap,
        plays_seen=plays,
        failed_hosts=failed,
        unreachable_hosts=unreachable,
        from_rotated_log=from_rotated,
        rotated_log_mtime=source.rotated_age,
        run_started_at=run_started_at,
        run_alive=run_alive,
        last_task=tasks[-1].group("name") if tasks else None,
    )
    verdict.reason = _describe(verdict)
    _log_verdict(verdict)
    return verdict


def _log_verdict(v: SelfUpdateVerdict) -> None:
    """Log *v* at a level that matches what is actually known (#19770).

    A run in progress is DEBUG; "unknown" is a WARNING and "did not finish" an
    ERROR, each once per run. Other degraded verdicts keep logging at ERROR.
    """
    levels = {STATE_RUNNING: logger.debug, STATE_UNKNOWN: logger.warning, STATE_ENDED_WITHOUT_RECAP: logger.error}
    emit = levels.get(v.state)
    if emit is None:
        if v.degraded:
            logger.error("self-update verdict: %s", v.reason)
        return
    run_key = v.run_started_at or "unstamped:" + ";".join(v.plays_seen)
    if v.state != STATE_RUNNING:
        if _reported_runs.get(v.state) == run_key:
            return
        _reported_runs[v.state] = run_key
    emit("self-update verdict: %s", v.reason)


def _describe(v: SelfUpdateVerdict) -> str:
    """Human-readable reason, naming what is missing rather than just 'failed'.

    #13125: when the verdict came from the rotated log it is qualified as such.
    An operator reading "completed, no failures" needs to know it describes the
    run before the last rotation, not one since.
    """
    stamp = f" [run started {v.run_started_at}]" if v.run_started_at else ""
    if not v.from_rotated_log:
        suffix = stamp
    elif v.rotated_log_mtime:
        suffix = f"{stamp} (from the log rotated at {v.rotated_log_mtime}; no self-update has run since)"
    else:
        suffix = f"{stamp} (from the rotated log; no self-update has run since)"
    if not v.complete:
        seen = ", ".join(v.plays_seen) if v.plays_seen else "none"
        if v.state == STATE_RUNNING:
            return f"self-update run in progress (plays started: {seen}){suffix}"
        if v.state == STATE_UNKNOWN:
            return (
                f"self-update run state unknown — no PLAY RECAP in the log (plays started: {seen}) "
                f"and whether the run is still alive could not be determined{suffix}"
            )
        return (
            f"self-update run did not finish — no PLAY RECAP in the log "
            f"(plays started: {seen}). The run was cut short; later plays did not execute.{suffix}"
        )
    if v.unreachable_hosts:
        return f"self-update finished with {v.unreachable_hosts} unreachable host(s){suffix}"
    if v.failed_hosts:
        # Redacted here: the reason reaches the status API and the log.
        named = f", first: '{redact_content(redact_text(v.failed_task))}'" if v.failed_task else ""
        return f"self-update finished with {v.failed_hosts} failed task(s){named}{suffix}"
    if v.nodes_offline:
        return f"self-update finished, but {v.nodes_offline} of {v.nodes_total} nodes are still offline{suffix}"
    return f"self-update completed ({len(v.plays_seen)} plays, no failures){suffix}"


__all__ = [
    "SelfUpdateVerdict",
    "STATE_RUNNING",
    "STATE_UNKNOWN",
    "STATE_ENDED_WITHOUT_RECAP",
    "read_self_update_verdict",
    "MAX_LOG_BYTES",
]
