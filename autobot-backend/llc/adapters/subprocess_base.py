# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared subprocess-lifecycle base for LLC CLI adapters (GH#9834).

`ClaudeCodeAdapter` and `CopilotLocalAdapter` (and their subscription variants)
ran the same external-CLI lifecycle — state-file management, PID probe, timeout
resolution, status polling, and SIGTERM→SIGKILL cancellation — with the bodies
duplicated near-verbatim (differing only in log name, file-name prefix, and a
claude-only post-cancel session clear). `subprocess_support` already shares the
prompt/credential layer (GH#9789); this base completes the consolidation for the
lifecycle.

A subclass provides:
- ``_LOG_NAME`` — for log messages
- ``_state_path`` — a staticmethod ``(output_dir, run_id) -> path`` (file-name
  prefix differs per adapter; kept module-level for the import contract)
- ``_invoke`` — command assembly + env + spawn (adapter-specific)
- optionally ``_post_cancel`` — a hook run after the process is killed
  (ClaudeCodeAdapter clears its Redis resume-session there)
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import time
from typing import Callable, Iterable, Optional

from autobot_shared.logging_manager import get_logger

from ..models.enums import LLCRunStatus
from .base import AdapterRunStatus, get_adapter
from .heartbeat_prompt import build_heartbeat_prompt
from .subprocess_support import (
    check_output_stall,
    probe_pid,
    probe_pid_identity,
    spawn_create_time,
    terminate_pid,
)

logger = get_logger(__name__)

SIGTERM_GRACE_SECONDS = 10
ADAPTER_TIMEOUT_SECONDS = 3600  # per-adapter default (preserves current behavior)
DEFAULT_TIMEOUT_SECONDS = 3600  # fallback when a state file omits timeout_seconds
DEFAULT_OUTPUT_DIR = "/tmp"  # nosec B108  # test/controlled code uses tmpdir intentionally

# GH#13099: a hung-but-alive process is indistinguishable from a working one
# without inspecting output. Both the Claude Code and Copilot CLIs stream their
# JSONL/text output line-buffered, so a healthy run produces bytes quickly and
# keeps producing them; a single long tool call (a build, a test suite) is the
# one legitimate quiet stretch, so the stall window is generous enough to
# outlast that without false-positiving, while still recovering a wedged slot
# in a fraction of the 3600s overall timeout.
FIRST_OUTPUT_DEADLINE_SECONDS = 120  # no output at all this long after spawn -> never started
STALL_DEADLINE_SECONDS = 600  # no NEW output this long after that -> stopped mid-run

# Per-user CLI install locations that a systemd service account's PATH typically
# does NOT include (GH#12478). Checked, in order, after a bare `shutil.which()`
# miss — e.g. the Claude Code CLI's curl installer lands in ~/.local/bin, and its
# npm installer lands in an npm global bin dir that is rarely on a service PATH.
_COMMON_CLI_INSTALL_DIRS: tuple[str, ...] = (
    "~/.local/bin",
    "/usr/local/bin",
    "~/.npm-global/bin",
)


PLACEHOLDER_PID = "0"


def placeholder_run_id(session_id: str) -> str:
    """The run id a transcript filename is built from, before the child exists.

    An adapter has to name its output file *before* spawning the process — the
    file is the child's stdout — so no pid exists yet and ``PLACEHOLDER_PID``
    stands in for it. The run id the adapter returns afterwards carries the
    real pid, so the two ids never agree.

    Anything recomputing a transcript path must therefore rebuild *this* id.
    Deriving it from the returned run id names a file no run has ever written,
    which is how a complete transcript sat on disk while the replay log stayed
    empty (#13614).
    """
    return f"{PLACEHOLDER_PID}/{session_id}"


def session_id_from_run_id(run_id: str) -> str:
    """The session half of a ``<pid>/<session>`` run id.

    Falls back to the whole string when there is no pid prefix, so a caller
    never has to guard the shape before asking.
    """
    return run_id.split("/", 1)[-1]


def adapter_transcript_helpers(
    adapter_type: str,
) -> Optional[tuple[Callable[..., str], Callable[..., str]]]:
    """The ``(_output_path, _state_path)`` pair for a subprocess adapter type.

    Resolved from the adapter object in the registry rather than from a
    type-name lookup table. A table is a second list of adapter types that has
    to be kept in step with the registry by hand, and the failure mode is
    silent: the missing entry makes transcript resolution return nothing, which
    is indistinguishable from a run that produced no transcript.

    Returns None when the type is unregistered, is not a subprocess adapter
    (in-process agents write no transcript), or declares neither helper.
    """
    try:
        adapter = get_adapter(adapter_type)
    except KeyError:
        return None
    if not is_subprocess_adapter(adapter):
        return None

    # Read off the class: both are staticmethods, and the base class only
    # *annotates* them, so an adapter that never assigned one yields None here
    # instead of inheriting some other adapter's scheme.
    output_path = getattr(type(adapter), "_output_path", None)
    state_path = getattr(type(adapter), "_state_path", None)
    if output_path is None or state_path is None:
        return None
    return output_path, state_path


def resolve_transcript_path(
    adapter_type: str,
    output_dir: str,
    agent_id: str,
    external_run_id: str,
) -> Optional[str]:
    """Locate the transcript a subprocess adapter run actually wrote (#13614, #14760).

    The state file is the authority, not a recomputed path. ``_output_path`` is
    called by the adapter *before* the process is spawned — it has to be, the
    file is the child's stdout — so the run id in its name is the placeholder
    ``0/<session>``, while the id the adapter returns is ``<pid>/<session>``.
    Two places deriving the same path from different inputs is how a complete
    37 KB transcript sat on disk while ``output_text`` stayed empty.

    When the state file is missing or unreadable the path is recomputed — but
    from the *placeholder* id the adapter actually named the file with, not
    from ``external_run_id``. Rebuilding it from the returned id names a file no
    run has ever written, so the fallback would miss every time, precisely in
    the case it exists to cover.

    Each adapter family supplies its own path pair, so the copilot scheme
    (``llc_copilot_*``) resolves as readily as the claude_code one
    (``llc_agent_*``); previously only the latter did (#14760).
    """
    helpers = adapter_transcript_helpers(adapter_type)
    if helpers is None:
        logger.warning(
            "No transcript path helpers for adapter_type %r — replay output cannot "
            "be resolved for run %s. A subprocess adapter must declare both "
            "_output_path and _state_path.",
            adapter_type,
            external_run_id,
        )
        return None
    output_path, state_path = helpers

    state_file = state_path(output_dir, external_run_id)
    try:
        with open(state_file, "r", encoding="utf-8") as fh:
            recorded = json.load(fh).get("output_file")
        if recorded:
            return str(recorded)
        logger.warning(
            "Adapter state file %s carries no output_file — falling back to the computed path",
            state_file,
        )
    except (OSError, ValueError):
        logger.warning(
            "Could not read adapter state file %s — falling back to the computed path",
            state_file,
        )

    return output_path(output_dir, agent_id, placeholder_run_id(session_id_from_run_id(external_run_id)))


def _common_cli_search_dirs() -> list[str]:
    """Common install dirs, plus the npm global bin dir when NPM_CONFIG_PREFIX is set."""
    dirs = list(_COMMON_CLI_INSTALL_DIRS)
    npm_prefix = os.environ.get("NPM_CONFIG_PREFIX")
    if npm_prefix:
        dirs.insert(0, str(pathlib.PurePosixPath(npm_prefix) / "bin"))
    return dirs


def resolve_cli_binary(
    binary_name: str,
    configured_path: Optional[str] = None,
    common_dirs: Optional[Iterable[str]] = None,
) -> Optional[str]:
    """Resolve *binary_name* to an absolute path via a robust 3-tier fallback (GH#12478).

    Resolution order:

    1. ``configured_path`` — an explicit operator-supplied override (e.g. an
       ssot_config field). Used only if it exists on disk and is executable.
    2. ``shutil.which(binary_name)`` — standard PATH lookup.
    3. Common per-user CLI install locations that a service account's PATH often
       excludes (``~/.local/bin``, ``/usr/local/bin``, the npm global bin dir).

    Returns ``None`` when the binary cannot be found anywhere so the caller can
    raise/log a clear, actionable error instead of silently skipping the run.
    """
    if configured_path:
        candidate = pathlib.Path(configured_path).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        logger.warning(
            "Configured CLI path %r for %r does not exist or is not executable; "
            "falling back to PATH / common install locations",
            configured_path,
            binary_name,
        )

    found = shutil.which(binary_name)
    if found:
        return found

    for directory in common_dirs if common_dirs is not None else _common_cli_search_dirs():
        candidate = pathlib.Path(directory).expanduser() / binary_name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)

    return None


def resolve_timeout(cfg: dict) -> int:
    """Resolve the run timeout via a 3-tier hierarchy:

    1. per-agent override (``adapter_config.timeout_seconds``)
    2. global env var ``LLC_DEFAULT_ADAPTER_TIMEOUT_SECONDS``
    3. per-adapter default (:data:`ADAPTER_TIMEOUT_SECONDS`)
    """
    if "timeout_seconds" in cfg:
        return int(cfg["timeout_seconds"])
    global_default = os.environ.get("LLC_DEFAULT_ADAPTER_TIMEOUT_SECONDS")
    if global_default:
        return int(global_default)
    return ADAPTER_TIMEOUT_SECONDS


def resolve_first_output_deadline(cfg: dict, default: int = FIRST_OUTPUT_DEADLINE_SECONDS) -> int:
    """Resolve the first-output deadline via the same 3-tier hierarchy (GH#13099):

    1. per-agent override (``adapter_config.first_output_deadline_seconds``)
    2. global env var ``AUTOBOT_LLC_FIRST_OUTPUT_DEADLINE_SECONDS``
    3. *default* — :data:`FIRST_OUTPUT_DEADLINE_SECONDS` unless the caller
       passes its own (PR#16284 review, #13099 AC4): a CLI whose output
       buffering is unverified or known to write only at exit needs a longer
       one, not the verified-streaming default.
    """
    if "first_output_deadline_seconds" in cfg:
        return int(cfg["first_output_deadline_seconds"])
    global_default = os.getenv("AUTOBOT_LLC_FIRST_OUTPUT_DEADLINE_SECONDS")
    if global_default:
        return int(global_default)
    return default


def resolve_stall_deadline(cfg: dict, default: int = STALL_DEADLINE_SECONDS) -> int:
    """Resolve the stall deadline via the same 3-tier hierarchy (GH#13099):

    1. per-agent override (``adapter_config.stall_deadline_seconds``)
    2. global env var ``AUTOBOT_LLC_STALL_DEADLINE_SECONDS``
    3. *default* — :data:`STALL_DEADLINE_SECONDS` unless the caller passes
       its own (PR#16284 review, #13099 AC4), for the same reason.
    """
    if "stall_deadline_seconds" in cfg:
        return int(cfg["stall_deadline_seconds"])
    global_default = os.getenv("AUTOBOT_LLC_STALL_DEADLINE_SECONDS")
    if global_default:
        return int(global_default)
    return default


def build_run_state(
    proc,
    session_id: str,
    agent_id: str,
    output_file: str,
    stderr_file: str | None,
    timeout_sec: int,
    first_output_sec: int,
    stall_sec: int,
) -> dict:
    """Assemble a CLI run's persisted state, shared by the Claude and Copilot adapters.

    ``create_time`` (PR#16284 review) is the PID-reuse guard that every later
    signal or status check verifies before acting on this PID. ``stderr_file=None``
    (no stderr sidecar file) omits that key.
    """
    state = {
        "pid": proc.pid,
        "session_id": session_id,
        "agent_id": agent_id,
        "output_file": output_file,
        "started_at": time.time(),
        "create_time": spawn_create_time(proc.pid),  # PR#16284 review
        "timeout_seconds": timeout_sec,
        "first_output_deadline_seconds": first_output_sec,  # GH#13099
        "stall_deadline_seconds": stall_sec,  # GH#13099
    }
    if stderr_file is not None:
        state["stderr_file"] = stderr_file  # GH#9992
    return state


def _stall_reason(state: dict, started_at: float) -> Optional[str]:
    """GH#13099: the run's stall/first-output failure reason, or None if healthy.

    ``output_file`` is absent from state files written before this field
    existed; such a run is simply not checked rather than treated as stalled.
    """
    output_file = state.get("output_file")
    if not output_file:
        return None
    first_output = state.get("first_output_deadline_seconds", FIRST_OUTPUT_DEADLINE_SECONDS)
    stall = state.get("stall_deadline_seconds", STALL_DEADLINE_SECONDS)
    return check_output_stall(output_file, started_at, first_output, stall)


class SubprocessLifecycleAdapter:
    """Common invoke-wrapper / status / cancel lifecycle for CLI subprocess adapters."""

    # Subclass configuration ------------------------------------------------
    _LOG_NAME: str = "SubprocessAdapter"
    # staticmethod (output_dir, run_id) -> str; set by each subclass.
    _state_path: Callable[[str, str], str]
    # staticmethod (output_dir, agent_id, run_id) -> str; set by each subclass.
    # Declared, not defaulted: an adapter that never sets it must be *findable*
    # rather than silently unresolvable, which is what #14760 was.
    _output_path: Callable[[str, str, str], str]
    # Name of the CLI binary required by this adapter (e.g. "claude", "gh").
    # Subclasses declare this; None means no external CLI required (GH#9793).
    _required_cli: Optional[str] = None
    # Opt-in (#20533): True only on adapters whose child env may carry role credentials.
    injects_role_credentials = False

    # CLI availability gate (GH#9793, robust resolution GH#12478) -----------
    def _configured_cli_path(self) -> Optional[str]:
        """Optional explicit CLI path override (e.g. from ssot_config).

        Default: not configured. Subclasses that expose an operator override
        (e.g. ``ClaudeCodeAdapter`` → ``AUTOBOT_CLAUDE_CLI_PATH``) return it here
        so both :meth:`is_cli_available` and the adapter's own invoke-time
        resolution agree on the same resolved binary.
        """
        return None

    def is_cli_available(self) -> bool:
        """Return True if the adapter's required CLI binary can be resolved.

        Called by the heartbeat scheduler before dispatch so that runs are
        skipped (logged) rather than dispatched and immediately FAILED when the
        CLI is absent. Resolution checks, in order: the configured override
        path, ``PATH``, then common per-user install locations (GH#12478).
        Adapters with no required CLI (``_required_cli is None``) always
        return True.
        """
        if self._required_cli is None:
            return True
        return resolve_cli_binary(self._required_cli, self._configured_cli_path()) is not None

    def cli_not_found_message(self) -> str:
        """Actionable message when ``_required_cli`` cannot be resolved anywhere (GH#12478).

        Used by the heartbeat scheduler to log/record a clear reason instead of a
        bare "not on PATH" skip. Subclasses with a configured-path override
        (e.g. ``ClaudeCodeAdapter``) override this to name the specific env var.
        """
        return (
            f"{self._required_cli!r} CLI not found on PATH or common install "
            "locations (~/.local/bin, /usr/local/bin, npm global bin); "
            "install it and ensure it's on the service account's PATH."
        )

    # Invoke ----------------------------------------------------------------
    async def invoke(self, agent_config: dict, context: dict) -> str:
        try:
            return await self._invoke(agent_config, context)
        except Exception as exc:
            logger.exception("%s.invoke failed: %s", self._LOG_NAME, exc)
            raise

    async def _invoke(self, agent_config: dict, context: dict) -> str:
        raise NotImplementedError

    def _build_prompt(self, context: dict) -> str:
        """Instruction plus the heartbeat context as Markdown (GH#9622/GH#9769, #20247)."""
        return build_heartbeat_prompt(context)

    # Status ----------------------------------------------------------------
    async def status(self, agent_config: dict, run_id: str) -> AdapterRunStatus:
        try:
            return await self._status(agent_config, run_id)
        except Exception as exc:
            logger.exception("%s.status failed: %s", self._LOG_NAME, exc)
            return AdapterRunStatus(status=LLCRunStatus.FAILED, error=str(exc))

    async def _status(self, agent_config: dict, run_id: str) -> AdapterRunStatus:
        cfg = agent_config.get("adapter_config", {})
        output_dir: str = cfg.get("output_dir", DEFAULT_OUTPUT_DIR)
        state = self._load_state(self._state_path(output_dir, run_id), output_dir)

        if state is None:
            try:
                pid = int(run_id.split("/")[0])
            except (ValueError, IndexError):
                return AdapterRunStatus(status=LLCRunStatus.FAILED, error=f"Unparseable run_id: {run_id!r}")
            return probe_pid(pid)

        pid: int = state["pid"]
        create_time: Optional[float] = state.get("create_time")
        timeout_sec: float = state.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        started_at: float = state.get("started_at", 0.0)

        # PR#16284 review: identity-verified liveness FIRST. A dead (or
        # PID-reused) process is judged by its exit/output, never as stalled
        # or timed out — that reorder let a normally-completed run, polled
        # long after its last write, get reported "stalled" and risked
        # signalling whatever unrelated process now holds that PID.
        liveness = probe_pid_identity(pid, create_time, self._LOG_NAME, run_id)  # #22555: mismatch never signalled
        if liveness.status is not LLCRunStatus.RUNNING:
            return liveness
        return await self._settle_running(agent_config, run_id, state, timeout_sec, started_at, liveness)

    async def _settle_running(
        self,
        agent_config: dict,
        run_id: str,
        state: dict,
        timeout_sec: float,
        started_at: float,
        liveness: AdapterRunStatus,
    ) -> AdapterRunStatus:
        """Timeout / stall / cancel handling for a verified-live run."""
        if time.time() - started_at > timeout_sec:
            logger.warning("%s: run_id %s timed out (%ss)", self._LOG_NAME, run_id, timeout_sec)
            await self.cancel(agent_config, run_id)
            return AdapterRunStatus(status=LLCRunStatus.TIMEOUT)

        stall_reason = _stall_reason(state, started_at)
        if stall_reason is not None:
            logger.warning("%s: run_id %s %s", self._LOG_NAME, run_id, stall_reason)
            await self.cancel(agent_config, run_id)
            return AdapterRunStatus(status=LLCRunStatus.FAILED, error=stall_reason)

        return liveness

    # Cancel ----------------------------------------------------------------
    async def cancel(self, agent_config: dict, run_id: str) -> None:
        try:
            await self._cancel(agent_config, run_id)
        except Exception as exc:
            logger.exception("%s.cancel failed: %s", self._LOG_NAME, exc)

    async def _cancel(self, agent_config: dict, run_id: str) -> None:
        cfg = agent_config.get("adapter_config", {})
        output_dir: str = cfg.get("output_dir", DEFAULT_OUTPUT_DIR)

        try:
            pid = int(run_id.split("/")[0])
        except (ValueError, IndexError):
            logger.error("%s.cancel: unparseable run_id %r", self._LOG_NAME, run_id)
            return

        # PR#16284 review: terminate_pid verifies pid still owns the state's
        # recorded create_time before signalling anything — None (no state,
        # or a pre-GH#13097 state file) means it will only probe, never
        # signal. We still continue to _post_cancel and state-file cleanup
        # regardless — the run must be fully cleaned up either way.
        state = self._load_state(self._state_path(output_dir, run_id), output_dir)
        create_time = state.get("create_time") if state else None
        await terminate_pid(pid, SIGTERM_GRACE_SECONDS, self._LOG_NAME, create_time)

        await self._post_cancel(agent_config, run_id)

        try:
            os.unlink(self._state_path(output_dir, run_id))
        except FileNotFoundError:
            pass

    async def _post_cancel(self, agent_config: dict, run_id: str) -> None:
        """Hook run after the process is killed, before the state file is removed.

        Default no-op; ClaudeCodeAdapter overrides it to clear its resume session.
        """

    # State file ------------------------------------------------------------
    @staticmethod
    def _load_state(state_file: str, safe_dir: str = DEFAULT_OUTPUT_DIR) -> Optional[dict]:
        try:
            resolved = pathlib.Path(state_file).resolve()
            base = pathlib.Path(safe_dir).resolve()
            if not resolved.is_relative_to(base):
                return None
            with open(resolved, encoding="utf-8") as fh:
                return json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError):
            return None


__all__ = [
    "SubprocessLifecycleAdapter",
    "SIGTERM_GRACE_SECONDS",
    "ADAPTER_TIMEOUT_SECONDS",
    "DEFAULT_TIMEOUT_SECONDS",
    "DEFAULT_OUTPUT_DIR",
    "FIRST_OUTPUT_DEADLINE_SECONDS",
    "STALL_DEADLINE_SECONDS",
    "resolve_timeout",
    "resolve_first_output_deadline",
    "resolve_stall_deadline",
    "resolve_cli_binary",
    "is_subprocess_adapter",
    "adapter_transcript_helpers",
    "resolve_transcript_path",
    "placeholder_run_id",
    "build_run_state",
    "session_id_from_run_id",
    "PLACEHOLDER_PID",
]


def is_subprocess_adapter(adapter: object) -> bool:
    """Return True if *adapter* is a :class:`SubprocessLifecycleAdapter` instance.

    Convenience predicate used by the heartbeat scheduler gate (GH#9793) so it
    can call ``is_cli_available()`` without importing from the adapters package.
    """
    return isinstance(adapter, SubprocessLifecycleAdapter)
