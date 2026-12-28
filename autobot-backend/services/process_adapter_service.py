# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Process Adapter Service (#1406, #1751)

Spawns background subprocesses, tracks their lifecycle, and enforces
per-agent concurrency limits. Queued processes run automatically when
a concurrency slot opens.

Boundary with long_running_operations (#1751):
    ProcessAdapterService — OS-level subprocess management.
        Runs external programs via asyncio.create_subprocess_exec, copies
        stdout/stderr to a log file as they arrive, enforces timeouts and
        per-agent concurrency, persists exit codes and the log's path and
        first part to the process_runs SQL table.

    long_running_operations (utils/) — In-process async task framework.
        Manages Python coroutines (indexing, test suites, security scans)
        with checkpoint/resume, WebSocket progress streaming, and
        OperationStatus tracking via the OperationManager singleton.

    When to use which:
        - External CLI tool / shell command  →  ProcessAdapterService
        - Python async function / coroutine  →  long_running_operations
"""

import asyncio
import codecs
import contextlib
import os
import signal as signal_module
import uuid
from pathlib import Path
from typing import Any, BinaryIO, Dict, List

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.log_dir import resolve_logs_dir
from autobot_shared.logging_manager import get_logger
from autobot_shared.subprocess_reap import GRACE_SECONDS, kill_and_reap
from autobot_shared.time_utils import now_utc
from constants.threshold_constants import TimingConstants
from models.process_run import ProcessRun, ProcessRunStatus

logger = get_logger(__name__)

_LOG_SUBDIR = "processes"
_LOG_EXCERPT_MAX = 8 * 1024  # 8 KB
_COPY_CHUNK = 64 * 1024
_DEFAULT_TIMEOUT = 300
_DEFAULT_MAX_CONCURRENCY = 1
_ABS_MAX_CONCURRENCY = 10
_VALID_SIGNALS = {"SIGTERM": signal_module.SIGTERM, "SIGKILL": signal_module.SIGKILL}


class ProcessAdapterService:
    """
    Spawns and manages background subprocesses for agents (#1406).

    Concurrency control: each agent has a configurable slot limit
    (default 1, max 10). Excess requests are queued and dispatched
    when a slot opens.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker,
        max_concurrency: int = _DEFAULT_MAX_CONCURRENCY,
    ) -> None:
        self._session_factory = session_factory
        self._max_concurrency = min(max_concurrency, _ABS_MAX_CONCURRENCY)
        self._running_counts: Dict[str, int] = {}
        self._queue: asyncio.Queue = asyncio.Queue()
        self._processes: Dict[str, asyncio.subprocess.Process] = {}
        self._dispatcher_task: asyncio.Task | None = None

    async def start(self) -> None:
        """Launch the background queue dispatcher (#1406)."""
        if self._dispatcher_task is None or self._dispatcher_task.done():
            self._dispatcher_task = asyncio.create_task(self._dispatch_loop(), name="process-dispatcher")
            logger.info("ProcessAdapterService dispatcher started")

    async def stop(self) -> None:
        """Stop the dispatcher and cancel pending processes (#1406)."""
        if self._dispatcher_task:
            self._dispatcher_task.cancel()
            try:
                await self._dispatcher_task
            except asyncio.CancelledError:
                pass
        logger.info("ProcessAdapterService dispatcher stopped")

    async def spawn_process(
        self,
        agent_id: str,
        command: str,
        args: List[str] | None = None,
        timeout_seconds: int = _DEFAULT_TIMEOUT,
        task_id: str | None = None,
    ) -> str:
        """
        Create a ProcessRun row and schedule the subprocess (#1406).

        Returns the process_run UUID string.
        """
        run_id = await self._create_run_row(agent_id, command, args or [], timeout_seconds, task_id)
        await self._queue.put(run_id)
        logger.info("Process %s queued for agent %s", run_id, agent_id)
        return str(run_id)

    async def get_process_status(self, process_id: str) -> Dict[str, Any] | None:
        """Return current status dict for process_id, or None if not found (#1406)."""
        async with self._session_factory() as session:
            row = await session.get(ProcessRun, uuid.UUID(process_id))
        if row is None:
            return None
        return _run_to_dict(row)

    async def signal_process(self, process_id: str, sig: str) -> bool:
        """
        Send a POSIX signal to a running process and what it started (#1406, #24129).

        A run lasts as long as its output, so what the command left in the background gets the signal also
        after the command itself has ended. Returns True if the signal was delivered, False otherwise.
        """
        sig_val = _VALID_SIGNALS.get(sig.upper())
        if sig_val is None:
            raise ValueError(f"Unknown signal: {sig!r}. Allowed: {list(_VALID_SIGNALS)}")
        proc = self._processes.get(process_id)
        if proc is None or not _signal_group(proc.pid, sig_val):
            logger.warning("Signal %s ignored: process %s not running", sig, process_id)
            return False
        logger.info("Signal %s sent to process %s", sig, process_id)
        return True

    async def get_agent_processes(
        self,
        agent_id: str,
        status_filter: str | None = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """Return recent ProcessRun records for agent_id (#1406)."""
        async with self._session_factory() as session:
            rows = await _query_agent_runs(session, agent_id, status_filter, limit)
        return [_run_to_dict(r) for r in rows]

    # -- Internal helpers --------------------------------------------------

    async def _dispatch_loop(self) -> None:
        """Consume from the queue and launch processes when slots open (#1406)."""
        logger.debug("Dispatcher loop running")
        while True:
            try:
                run_id = await self._queue.get()
                await self._wait_for_slot_and_run(run_id)
            except asyncio.CancelledError:
                return
            except Exception:
                logger.exception("Dispatcher loop error (continuing)")

    async def _wait_for_slot_and_run(self, run_id: uuid.UUID) -> None:
        """Block until agent has a free concurrency slot, then launch (#1406)."""
        agent_id = await self._fetch_agent_id(run_id)
        if agent_id is None:
            return
        while self._running_counts.get(agent_id, 0) >= self._max_concurrency:
            await asyncio.sleep(TimingConstants.SHORT_DELAY)
        self._running_counts[agent_id] = self._running_counts.get(agent_id, 0) + 1
        fire_and_forget(self._run_process(run_id, agent_id), name=f"proc-{run_id}")

    async def _fetch_agent_id(self, run_id: uuid.UUID) -> str | None:
        """Load agent_id for a run. Helper (#1406)."""
        async with self._session_factory() as session:
            row = await session.get(ProcessRun, run_id)
            return row.agent_id if row else None

    async def _run_process(self, run_id: uuid.UUID, agent_id: str) -> None:
        """Execute subprocess and persist outcome (#1406)."""
        log_path = None
        try:
            log_path = _log_path(run_id)
            with await asyncio.to_thread(_create_log, log_path) as log:
                command, args, timeout = await self._mark_running(run_id, log_path)
                proc = await _spawn_subprocess(command, args)
                self._processes[str(run_id)] = proc
                timed_out = await self._log_until_end(proc, log, run_id, timeout)
            if timed_out:
                await asyncio.to_thread(_append_line, log_path, "timeout exceeded")
            await self._finalize_run(run_id, proc.returncode, timed_out, await asyncio.to_thread(_excerpt, log_path))
        except asyncio.CancelledError:
            await self._mark_ended(run_id, ProcessRunStatus.CANCELLED, "Stopped before it ended", log_path)
            raise
        except Exception:
            logger.exception("Unexpected error in process run %s", run_id)
            await self._mark_ended(run_id, ProcessRunStatus.FAILED, "Internal process runner error", log_path)
        finally:
            self._processes.pop(str(run_id), None)
            self._running_counts[agent_id] = max(0, self._running_counts.get(agent_id, 1) - 1)
            logger.info("Process slot released for agent %s", agent_id)

    async def _mark_running(self, run_id: uuid.UUID, log_path: Path) -> tuple[str, List[str], int]:
        """Transition row to RUNNING with its log; return (command, args, timeout) (#1406, #24129)."""
        async with self._session_factory() as session:
            row = await session.get(ProcessRun, run_id)
            row.status = ProcessRunStatus.RUNNING.value
            row.started_at = now_utc()
            row.log_path = str(log_path)
            cmd, args, timeout = row.command, row.args or [], row.timeout_seconds
            await session.commit()
        logger.info("Process %s started", run_id)
        return cmd, args, timeout

    async def _log_until_end(
        self, proc: asyncio.subprocess.Process, log: BinaryIO, run_id: uuid.UUID, timeout: int
    ) -> bool:
        """Copy the output to *log* until it ends; after *timeout* seconds stop the run. Returns whether it was stopped.

        The end is the end of the output, so a child that still holds it belongs to the run. One that gave the output
        up lives on after a run that ended by itself; a run that is stopped, or fails, takes the whole group with it.
        However this is left, nothing is written to the log after it.
        """
        copying = asyncio.ensure_future(_copy_output(proc, log))
        try:
            ended, _ = await asyncio.wait({copying}, timeout=timeout)
            if ended:
                await copying  # raises when the log could not be written
                return False
            logger.warning("Process %s timed out after %ss", run_id, timeout)
            await _stop_group(proc)
            await asyncio.wait({copying}, timeout=GRACE_SECONDS)  # what the process had printed before it was stopped
            return True
        except BaseException:
            await _stop_group(proc)
            raise
        finally:
            await _end_copy(copying, run_id)

    async def _finalize_run(self, run_id: uuid.UUID, returncode: int | None, timed_out: bool, excerpt: str) -> None:
        """Persist final status, exit_code and log excerpt to DB (#1406)."""
        if timed_out:
            status = ProcessRunStatus.TIMED_OUT.value
        else:
            status = ProcessRunStatus.COMPLETED.value if returncode == 0 else ProcessRunStatus.FAILED.value
        exit_code = None if timed_out else returncode
        async with self._session_factory() as session:
            row = await session.get(ProcessRun, run_id)
            if row:
                row.status = status
                row.exit_code = exit_code
                row.signal = "SIGKILL" if timed_out else None
                row.log_excerpt = excerpt
                row.completed_at = now_utc()
            await session.commit()
        logger.info("Process %s finalised: status=%s exit=%s", run_id, status, exit_code)

    async def _mark_ended(
        self, run_id: uuid.UUID, status: ProcessRunStatus, reason: str, log_path: Path | None
    ) -> None:
        """Set *status* with a short reason in log_excerpt and at the end of a log that exists (#1406, #24129)."""
        if log_path is not None:
            await asyncio.to_thread(_append_line, log_path, reason)
        async with self._session_factory() as session:
            row = await session.get(ProcessRun, run_id)
            if row:
                row.status = status.value
                row.log_excerpt = reason[:_LOG_EXCERPT_MAX]
                row.completed_at = now_utc()
            await session.commit()

    async def _create_run_row(
        self,
        agent_id: str,
        command: str,
        args: List[str],
        timeout_seconds: int,
        task_id: str | None,
    ) -> uuid.UUID:
        """Insert a QUEUED ProcessRun row and return its UUID (#1406)."""
        run_id = uuid.uuid4()
        async with self._session_factory() as session:
            session.add(
                ProcessRun(
                    id=run_id,
                    agent_id=agent_id,
                    task_id=task_id,
                    command=command,
                    args=args,
                    status=ProcessRunStatus.QUEUED.value,
                    timeout_seconds=timeout_seconds,
                )
            )
            await session.commit()
        return run_id


# -- Module-level helpers --------------------------------------------------


async def _spawn_subprocess(command: str, args: List[str]) -> asyncio.subprocess.Process:
    """Launch the subprocess as the leader of its own group. Raises OSError on failure (#1406).

    Its output is a pipe and not the log itself: a command that opens /dev/stderr anew would empty a file (#24129).
    """
    return await asyncio.create_subprocess_exec(
        command, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True
    )


async def _copy_output(proc: asyncio.subprocess.Process, log: BinaryIO) -> None:
    """Write each part of the output to *log* as it arrives, then wait for the exit code (#24129)."""
    while part := await proc.stdout.read(_COPY_CHUNK):
        writing = asyncio.ensure_future(asyncio.to_thread(_write_now, log, part))
        try:
            await asyncio.shield(writing)
        except asyncio.CancelledError:
            await writing  # a cancelled copy leaves no thread behind that still writes, and says when the write failed
            raise
    await proc.wait()


async def _end_copy(copying: asyncio.Future, run_id: uuid.UUID) -> None:
    """End the copy together with the write it has begun, and say when the log misses output."""
    copying.cancel()
    await asyncio.wait({copying})
    if copying.cancelled():
        logger.warning("The log of process %s ends before its output did", run_id)
    elif error := copying.exception():
        logger.warning("The log of process %s is not complete: %s", run_id, error)


def _write_now(log: BinaryIO, part: bytes) -> None:
    log.write(part)
    log.flush()


def _signal_group(group: int, sig: int) -> bool:
    """Signal the process that leads *group* and what it started; False when nobody got the signal."""
    if group <= 1:  # killpg(1) would reach every process of this user
        return False
    try:
        os.killpg(group, sig)
    except ProcessLookupError:
        return False
    except PermissionError:
        logger.warning("Not permitted to signal process group %d (it runs as another user)", group)
        return False
    return True


async def _stop_group(proc: asyncio.subprocess.Process) -> None:
    """Kill the process and what it started; a stop that fails must not hide why the run is stopped."""
    with contextlib.suppress(OSError):
        await kill_and_reap(proc, process_group=True)


def _log_path(run_id: uuid.UUID) -> Path:
    """Where the output of *run_id* goes."""
    return resolve_logs_dir() / _LOG_SUBDIR / f"{run_id}.log"


def _create_log(log_path: Path) -> BinaryIO:
    """Open the log of one run."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    return open(log_path, "ab")


def _append_line(log_path: Path, line: str) -> None:
    """Add *line* on a line of its own; a log that cannot be written is reported and ends nothing."""
    try:
        with open(log_path, "ab+") as log:
            if log.tell():
                log.seek(-1, os.SEEK_END)
                if log.read(1) != b"\n":
                    log.write(b"\n")
            log.write(f"{line}\n".encode("utf-8"))
    except OSError as exc:
        logger.warning("Could not add to the process log: %s", exc)


def _excerpt(log_path: Path) -> str:
    """The first _LOG_EXCERPT_MAX bytes of the log, without a character cut at the end (#1406).

    A NUL is replaced: PostgreSQL stores none in a text column, and the run would count as failed for it (#24129).
    """
    try:
        with open(log_path, "rb") as log:
            text = codecs.getincrementaldecoder("utf-8")(errors="replace").decode(log.read(_LOG_EXCERPT_MAX))
        return text.replace("\0", "\N{REPLACEMENT CHARACTER}")
    except OSError as exc:  # the run ended as it did, whatever happened to its log
        logger.warning("Could not read the process log: %s", exc)
        return ""


async def _query_agent_runs(
    session: AsyncSession,
    agent_id: str,
    status_filter: str | None,
    limit: int,
) -> List[ProcessRun]:
    """Query ProcessRun rows for agent_id with optional status filter (#1406)."""
    stmt = select(ProcessRun).where(ProcessRun.agent_id == agent_id).order_by(ProcessRun.created_at.desc()).limit(limit)
    if status_filter:
        stmt = stmt.where(ProcessRun.status == status_filter)
    result = await session.execute(stmt)
    return list(result.scalars().all())


def _run_to_dict(row: ProcessRun) -> Dict[str, Any]:
    """Serialise a ProcessRun ORM row to a plain dict (#1406)."""
    return {
        "id": str(row.id),
        "agent_id": row.agent_id,
        "task_id": row.task_id,
        "command": row.command,
        "args": row.args,
        "status": row.status,
        "exit_code": row.exit_code,
        "signal": row.signal,
        "log_excerpt": row.log_excerpt,
        "log_path": row.log_path,
        "timeout_seconds": row.timeout_seconds,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "completed_at": row.completed_at.isoformat() if row.completed_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
