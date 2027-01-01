# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Provision Progress Tracker (Issue #3033)

Provides heartbeat / elapsed-time messages during long-running Ansible tasks
(e.g. ``ollama pull``, ``npm install``, ``pip install``) that emit no output
for extended periods and would otherwise leave the UI appearing stuck.

Usage::

    async with TaskProgressTracker(task_name, progress_callback) as tracker:
        # ... await long operation ...

The tracker fires a "Still running..." heartbeat via ``progress_callback``
every ``HEARTBEAT_INTERVAL_SECONDS`` while the ``async with`` block is active.
"""

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Callable

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.job_liveness import JOB_SILENCE_LIMIT_SECONDS, shows_no_sign_of_life
from services.ansible_utils import _extract_failure_summary

logger = logging.getLogger(__name__)

# How often (in seconds) to emit a heartbeat for a silent task.
HEARTBEAT_INTERVAL_SECONDS: int = 5

# Persistent log of fleet provisioning runs (#1455).
PROVISION_LOG_PATH = Path("/var/log/autobot/provision-wizard.log")

# #14856: how long a provision run may show no progress before a caller may
# treat its "running" status as abandoned and start a new one. Generous on
# purpose -- every log line from the playbook stamps progress, so this bounds
# the gap between two signs of life, not the run's total duration.
PROVISION_STALE_SECONDS = env_int_clamped("AUTOBOT_PROVISION_STALE_SECONDS", JOB_SILENCE_LIMIT_SECONDS, min_v=60)

# Known slow task patterns mapped to human-readable duration estimates.
# Patterns are matched (case-insensitively) against the Ansible task name.
SLOW_TASK_HINTS: dict[str, str] = {
    r"ollama\s+pull": "5-15 min per model",
    r"npm\s+install": "1-3 min",
    r"npm\s+ci": "1-3 min",
    r"npm\s+run\s+build": "1-3 min",
    r"rebuild.*frontend": "1-3 min",
    r"frontend.*rebuild": "1-3 min",
    r"build.*frontend": "1-3 min",
    r"pip\s+install": "2-5 min",
    r"pip3\s+install": "2-5 min",
    r"install.*requirements": "2-5 min",
    r"vite\s+build": "30-60s",
    r"apt(-get)?\s+(install|upgrade|dist-upgrade)": "1-5 min",
    r"docker\s+pull": "2-10 min",
    r"git\s+clone": "30s-5 min",
    r"wait.*healthy": "up to 10 min",
    r"wait.*backend": "up to 10 min",
    r"create.*venv|virtualenv": "30-60s",
    r"filtered.*requirements": "2-5 min",
    r"requirements.*filtered": "2-5 min",
    r"install.*package": "1-3 min",
    r"sync.*code": "30-60s",
    r"rsync": "30-60s",
}

_TASK_NAME_MAX_LEN = 60


def _get_slow_task_hint(task_name: str) -> str | None:
    """Return an estimated-duration hint for *task_name*, or ``None``.

    Tries each pattern in ``SLOW_TASK_HINTS`` against the full task name using
    a case-insensitive substring search.

    Args:
        task_name: Ansible task name string to match.

    Returns:
        Human-readable estimate string, e.g. ``"5-15 min per model"``, or
        ``None`` when no pattern matches.
    """
    lower = task_name.lower()
    for pattern, hint in SLOW_TASK_HINTS.items():
        if re.search(pattern, lower):
            return hint
    return None


def format_elapsed(seconds: float) -> str:
    """Format *seconds* as a human-readable elapsed string.

    Examples::

        format_elapsed(45)    -> "45s"
        format_elapsed(90)    -> "1m 30s"
        format_elapsed(3665)  -> "1h 1m 5s"

    Args:
        seconds: Elapsed time in seconds (may be fractional).

    Returns:
        Compact human-readable string.
    """
    secs = int(seconds)
    if secs < 60:
        return f"{secs}s"
    minutes, secs = divmod(secs, 60)
    if minutes < 60:
        return f"{minutes}m {secs}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m {secs}s"


class TaskProgressTracker:
    """Async context manager that sends periodic heartbeats during a task.

    While the ``async with`` block is active a background coroutine wakes up
    every ``HEARTBEAT_INTERVAL_SECONDS`` and calls *progress_callback* with::

        {
            "stage": "heartbeat",
            "message": "Still running... (elapsed: 2m 15s) [npm install — est. 1-3 min]"
        }

    The task name (truncated to 60 chars) is always included so the user can
    see what is running.  The ``— est. <hint>`` suffix is added when the task
    name matches a pattern in ``SLOW_TASK_HINTS``.

    Args:
        task_name: Ansible task name (used for slow-task hint lookup and logs).
        progress_callback: Async callable that accepts a ``dict`` with ``stage``
            and ``message`` keys.  Must not raise — errors are swallowed and
            logged at DEBUG level to avoid disrupting the calling coroutine.
        heartbeat_interval: Override the default heartbeat cadence (seconds).
            Primarily used in tests.
    """

    def __init__(
        self,
        task_name: str,
        progress_callback: Callable | None,
        *,
        heartbeat_interval: int = HEARTBEAT_INTERVAL_SECONDS,
    ) -> None:
        self._task_name = task_name
        self._progress_callback = progress_callback
        self._heartbeat_interval = heartbeat_interval
        self._start_time: float = 0.0
        self._heartbeat_task: asyncio.Task | None = None

    async def __aenter__(self) -> "TaskProgressTracker":
        self._start_time = time.monotonic()
        if self._progress_callback is not None:
            self._heartbeat_task = asyncio.ensure_future(self._heartbeat_loop())
            logger.debug("TaskProgressTracker started for task: %s", self._task_name)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            try:
                await self._heartbeat_task
            except asyncio.CancelledError:
                pass
            self._heartbeat_task = None
            logger.debug(
                "TaskProgressTracker stopped for task: %s (elapsed: %s)",
                self._task_name,
                format_elapsed(time.monotonic() - self._start_time),
            )

    @property
    def elapsed_seconds(self) -> float:
        """Seconds since the tracker was entered."""
        return time.monotonic() - self._start_time

    async def _heartbeat_loop(self) -> None:
        """Send periodic heartbeat messages until cancelled."""
        hint = _get_slow_task_hint(self._task_name)
        display_name = (
            self._task_name[:_TASK_NAME_MAX_LEN] + "…" if len(self._task_name) > _TASK_NAME_MAX_LEN else self._task_name
        )
        try:
            while True:
                await asyncio.sleep(self._heartbeat_interval)
                elapsed_str = format_elapsed(self.elapsed_seconds)
                if hint:
                    msg = f"Still running... (elapsed: {elapsed_str}) [{display_name} — est. {hint}]"
                else:
                    msg = f"Still running... (elapsed: {elapsed_str}) [{display_name}]"
                try:
                    await self._progress_callback({"stage": "heartbeat", "message": msg})
                except Exception as exc:
                    logger.debug("TaskProgressTracker: progress_callback error: %s", exc)
        except asyncio.CancelledError:
            pass


def write_provision_log(line: str) -> None:
    """Append a line to the persistent provision log (#1455)."""
    try:
        PROVISION_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(PROVISION_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def mark_progress(state: dict) -> None:
    """Stamp that *state* is still doing something (#14856)."""
    state["last_progress_at"] = time.time()


def is_stale(state: dict) -> bool:
    """True when *state* claims ``"running"`` but has shown no sign of life.

    The rule is ``autobot_shared.job_liveness``. Falls back to ``started_at``
    for a run that never stamped progress.
    """
    return shows_no_sign_of_life(state.get("last_progress_at") or state.get("started_at"), PROVISION_STALE_SECONDS)


def progress_line_type(stage: str, message: str) -> str:
    """What a playbook progress message is; the one place that says so (#21849)."""
    if stage in ("heartbeat", "phase"):
        return stage
    if stage.endswith("_complete") or stage == "complete":
        return "success"
    if "error" in message.lower() or "failed" in message.lower():
        return "error"
    return "task"


def append_line(state: dict, line: str, line_type: str = "info") -> str:
    """Add a line to the run's log with its type, which a reader of the log gets with it."""
    state["output_lines"].append(line)
    state.setdefault("line_types", []).append(line_type)
    return line_type


def handle_provision_result(state: dict, result: dict) -> str:
    """Record a finished playbook run in *state* and the log (#1455); answer "completed" or "failed".

    The status is not set here: the run is still "running" until its closing work is done (#21849).
    """
    raw_output = result.get("output", "")
    if raw_output:
        for line in raw_output.splitlines():
            append_line(state, line)  # raw output: "info", whatever its words
            write_provision_log(line)

    if result.get("success"):
        write_provision_log("SUCCESS: Fleet provisioning completed")
        logger.info("Fleet provisioning completed successfully")
        return "completed"
    else:
        rc = result.get("returncode", -1)
        summary = _extract_failure_summary(raw_output)
        state["error"] = summary or f"Ansible exited with code {rc}"
        write_provision_log(f"FAILED: {state['error']}")
        logger.error("Fleet provisioning failed (rc=%s): %s", rc, state["error"])
        return "failed"


class ProvisionRun:
    """One run: its own state, and frames under its own identity (#21849).

    All a run writes goes to the state it was started with, so a run that was given up as stale and
    still reports cannot touch the log or the outcome of the run that replaced it. ``channel`` is the
    websocket manager.
    """

    def __init__(self, state: dict, channel) -> None:
        self.state = state
        self.channel = channel
        self.run_id = state["started_at"]

    async def log(self, log_type: str, message: str, line: int | None = None) -> None:
        await self.channel.send_provision_log(log_type, message, line=line, run=self.run_id)

    async def status(self, status: str, stage: str = "", error: str | None = None) -> None:
        elapsed = time.time() - (self.run_id or time.time())
        await self.channel.send_provision_status(status, stage, elapsed, error=error, run=self.run_id)

    async def progress(self, progress: dict) -> None:
        """Playbook progress -> provision log, state and websocket (#2754)."""
        message = progress.get("message", "")
        stage = progress.get("stage", "")
        if not message:
            return
        log_type = append_line(self.state, message, progress_line_type(stage, message))
        line = len(self.state["output_lines"])
        write_provision_log(message)
        mark_progress(self.state)  # #14856
        await self.log(log_type, message, line=line)
        await self.status("running", stage)

    def finish(self, outcome: str) -> None:
        """End the run as "completed" or "failed": from here a new one may be started."""
        self.state["status"] = outcome
        self.state["finished_at"] = time.time()

    async def fail(self, error: str, file_log: str | None = None) -> None:
        """Record a failed run in the state, the provision log and the websocket."""
        self.state["error"] = error
        self.finish("failed")
        write_provision_log(f"ERROR: {file_log or error}")
        await self.status("failed", error=error)
        await self.log("error", error)

    async def report(self) -> None:
        """Send the final log line and status of a playbook run that has been finished."""
        if self.state["status"] == "completed":
            # The line goes first: a watcher closes its socket on the final status.
            await self.log("success", "Fleet provisioning completed successfully")
            await self.status("completed", "complete")
        else:
            error = self.state.get("error") or "Provisioning failed"
            await self.status("failed", error=error)
            await self.log("error", f"Provisioning failed — {error}")
