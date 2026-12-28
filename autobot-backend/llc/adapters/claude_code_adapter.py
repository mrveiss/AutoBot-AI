# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""ClaudeCodeAdapter — runs Claude Code CLI sessions as LLC agent heartbeats (GH#8258, GH#9030).

adapter_config schema::

    {
        "model": "sonnet",   # a tier alias or a pinned ID (autobot_shared.ssot_claude_models)
        "max_turns": 10,
        "allowed_tools": ["Bash", "Read"],
        "output_dir": "/tmp",
        "timeout_seconds": 3600,
        "streaming_watchdog_timeout_seconds": 120,
        "workspace_dir": "/path/to/worktree"
    }

``run_id`` is ``"<pid>/<session_id>"``.
``workspace_dir`` sets the subprocess cwd; if the directory has been deleted the
adapter retries without it and clears the config value for subsequent calls.
``streaming_watchdog_timeout_seconds`` configures per-agent silent-stream timeout
(defaults to 120s global, overridable per adapter or per agent).

The state-file / status / cancel lifecycle is shared via
:class:`SubprocessLifecycleAdapter` (GH#9834).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import replace
from typing import Optional

from autobot_shared.cli_tool_flags import safe_model_arg, sanitize_tool_names
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.ssot_config import config as _ssot_config

from ..models.enums import LLCRunStatus
from .base import AdapterRunStatus
from .claude_result_failure import (
    is_auth_failure_output,
    is_failed_result_event,
    is_turn_limit_result,
    resolve_result_event,
    run_billing,
)
from .heartbeat_prompt import agent_api_tool_pattern
from .subprocess_base import DEFAULT_OUTPUT_DIR as _DEFAULT_OUTPUT_DIR
from .subprocess_base import SIGTERM_GRACE_SECONDS as _SIGTERM_GRACE_SECONDS
from .subprocess_base import SubprocessLifecycleAdapter, placeholder_run_id
from .subprocess_base import resolve_cli_binary as _resolve_cli_binary
from .subprocess_base import resolve_first_output_deadline as _resolve_first_output_deadline
from .subprocess_base import resolve_stall_deadline as _resolve_stall_deadline
from .subprocess_base import resolve_timeout as _resolve_timeout
from .subprocess_support import (
    extract_usage,
    inject_agent_credentials,
    is_identity_mismatch,
    is_rate_limit_output,
    read_output_tail,
    serialize_invoke_context,
    spawn_create_time,
    spawn_with_workspace_retry,
)

logger = get_logger(__name__)

_SESSION_TTL_SECONDS = 4 * 3600
_SESSION_KEY = "llc:agent:{agent_id}:claude_session"

# Fixed run-failure reasons (#20202). Short and constant on purpose: they reach the
# run record and the log, so they never carry CLI output, tokens or transcript text.
AUTH_FAILED_REASON = "claude CLI authentication failed - re-authenticate the agent's Claude login"
ERROR_RESULT_REASON = "claude CLI reported an error result"
TURN_LIMIT_REASON = "claude CLI stopped at its turn limit"

# Re-exported for the import contract (subscription adapter + tests rely on these).
__all__ = [
    "ClaudeCodeAdapter",
    "_output_path",
    "_state_path",
    "_resolve_claude_cli",
    "_resolve_timeout",
    "_SIGTERM_GRACE_SECONDS",
    "_DEFAULT_OUTPUT_DIR",
]


def _redis_session_key(agent_id: str) -> str:
    return _SESSION_KEY.format(agent_id=agent_id)


def _output_path(output_dir: str, agent_id: str, run_id: str) -> str:
    safe_run = run_id.replace("/", "_")
    return os.path.join(output_dir, f"llc_agent_{agent_id}_{safe_run}.jsonl")


def _state_path(output_dir: str, run_id: str) -> str:
    safe_run = run_id.replace("/", "_")
    return os.path.join(output_dir, f"llc_state_{safe_run}.json")


def _is_unresumable_session_output(text: str) -> bool:
    """True when CLI output says the resume session id does not exist (#12683).

    Matched on the CLI's own wording. Kept deliberately narrow: a broader match
    would clear a valid session on unrelated errors, forcing agents to lose
    conversation continuity for no reason.
    """
    if not text:
        return False
    lowered = text.lower()
    return "no conversation found with session id" in lowered


def _stderr_path(output_file: str) -> str:
    """Sidecar stderr capture next to the stdout .jsonl (GH#9992)."""
    return f"{output_file}.stderr.log"


# GH#12478: `claude` often lands off the service account's PATH (e.g. a
# per-user npm/curl install into ~/.local/bin). Resolution order: the
# AUTOBOT_CLAUDE_CLI_PATH override, then PATH, then common per-user install
# locations — see resolve_cli_binary(). Kept as the exact message the
# heartbeat-skip path surfaces (CLAUDE_CLI_NOT_FOUND_MESSAGE) for consistency
# between the invoke-time RuntimeError and the pre-dispatch skip reason.
CLAUDE_CLI_NOT_FOUND_MESSAGE = (
    "claude CLI not found on PATH or configured location; install it or set AUTOBOT_CLAUDE_CLI_PATH"
)


def _resolve_claude_cli() -> str:
    path = _resolve_cli_binary("claude", _ssot_config.path.claude_cli_path or None)
    if path is None:
        raise RuntimeError(CLAUDE_CLI_NOT_FOUND_MESSAGE)
    return path


class ClaudeCodeAdapter(SubprocessLifecycleAdapter):
    """Adapter that manages agent runs as Claude Code CLI subprocess sessions."""

    _LOG_NAME = "ClaudeCodeAdapter"
    _state_path = staticmethod(_state_path)
    _output_path = staticmethod(_output_path)
    _required_cli = "claude"  # GH#9793: CLI-availability gate in heartbeat dispatch
    injects_role_credentials = True  # role credentials may enter the child env (#20533)

    def _configured_cli_path(self) -> Optional[str]:
        """AUTOBOT_CLAUDE_CLI_PATH override, if set (GH#12478)."""
        return _ssot_config.path.claude_cli_path or None

    def cli_not_found_message(self) -> str:
        """Actionable, config-aware message when `claude` cannot be resolved (GH#12478)."""
        return CLAUDE_CLI_NOT_FOUND_MESSAGE

    @staticmethod
    def _tool_permission_args(cfg: dict, extra_allowed: Optional[str] = None) -> list[str]:
        """Build --allowedTools/--disallowedTools argv from adapter config (GH#11186).

        ``disallowed_tools`` enforces a governed agent's forbidden tools on the
        external claude CLI. Both lists are sanitized (empty/flag-looking/
        delimiter-bearing names dropped) via the shared ``sanitize_tool_names``.
        ``extra_allowed`` is the one command a heartbeat run is granted (#20247); it is
        added to the agent's own ``allowed_tools`` and never overrides ``disallowed_tools``.
        """
        args: list[str] = []
        allowed = sanitize_tool_names([*(cfg.get("allowed_tools") or []), *([extra_allowed] if extra_allowed else [])])
        if allowed:
            args += ["--allowedTools", ",".join(allowed)]
        disallowed = sanitize_tool_names(cfg.get("disallowed_tools"))
        if disallowed:
            args += ["--disallowedTools", ",".join(disallowed)]
        return args

    @staticmethod
    def _model_args(cfg: dict) -> list[str]:
        """``--model <name>`` for a safe configured model; nothing otherwise (#20268).

        A value that is not a plain model name (leading ``-``, whitespace) would be parsed
        as another flag, so it is refused and logged without its content.
        """
        configured = cfg.get("model")
        if not configured:
            return []
        model = safe_model_arg(configured)
        if model is None:
            logger.warning("ClaudeCodeAdapter: configured model is not a safe model name - omitting --model")
            return []
        return ["--model", model]

    @staticmethod
    def _build_command(
        cli: str,
        resume_session_id: Optional[str],
        cfg: dict,
        prompt: str,
        *,
        session_id: str,
        agent_api_tool: Optional[str] = None,
    ) -> list[str]:
        """Build the claude CLI argv (GH#11186). Pure and unit-testable.

        Tool-permission flags (``--allowedTools``/``--disallowedTools``) apply on
        BOTH fresh and resumed invocations — they scope the current run, so a
        governed agent's forbidden tools stay enforced across ``--resume``.
        ``--model`` applies on BOTH too: the CLI honours it with ``--resume`` (init event
        reports the requested model, #20268), so a configured change takes effect on the
        next run. ``--max-turns`` is a session-establishment option (fresh only).
        The prompt is passed positionally after ``--`` so a prompt starting with
        ``-`` can never be parsed as an option (matches the execution backend).

        ``session_id`` is keyword-only and required so a caller cannot silently
        omit it and reintroduce #12848 — a fresh run that does not claim an id
        stores one the CLI never saw, and every later resume fails.
        """
        # #12683: Claude Code rejects `--print --output-format stream-json`
        # unless --verbose is also present ("Error: When using --print,
        # --output-format=stream-json requires --verbose"), so every fresh run
        # died before doing any work. --verbose does not change the stream-json
        # payload we parse; it only satisfies that CLI precondition.
        cmd: list[str] = [cli, "--output-format", "stream-json", "--print", "--verbose"]
        if resume_session_id:
            cmd += ["--resume", resume_session_id]
        else:
            # #12848: claim the id we generated instead of letting the CLI mint
            # its own. Without this the id stored for a later --resume is one the
            # CLI has never heard of, so EVERY resume fails with "No conversation
            # found with session ID" and agents never carry context between runs.
            # Verified against Claude Code 2.1.220: --session-id is adopted
            # verbatim and --resume with that id replays the conversation.
            cmd += ["--session-id", session_id]
            max_turns = cfg.get("max_turns")
            if max_turns is not None:
                cmd += ["--max-turns", str(max_turns)]
        cmd += ClaudeCodeAdapter._model_args(cfg)
        cmd += ClaudeCodeAdapter._tool_permission_args(cfg, agent_api_tool)
        cmd.append("--")
        cmd.append(prompt)
        return cmd

    async def _invoke(self, agent_config: dict, context: dict) -> str:
        cli = _resolve_claude_cli()
        agent_id: str = agent_config.get("agent_id", "unknown")
        cfg = agent_config.get("adapter_config", {})

        output_dir: str = cfg.get("output_dir", _DEFAULT_OUTPUT_DIR)
        timeout_sec: int = _resolve_timeout(cfg)
        # GH#13099 AC4 / PR#16284 review: the global stall/first-output
        # defaults are appropriate here, not just assumed — _build_command
        # passes --output-format stream-json --print --verbose (below), so
        # the CLI is verified to emit one JSON object per line as the turn
        # progresses (that incremental JSONL is exactly what final_result_event()
        # and the mid-run rate-limit scan in _status() read), not a single
        # blob buffered to exit.
        first_output_sec: int = _resolve_first_output_deadline(cfg)
        stall_sec: int = _resolve_stall_deadline(cfg)

        session_id = str(uuid.uuid4())
        run_id_placeholder = placeholder_run_id(session_id)
        output_file = _output_path(output_dir, agent_id, run_id_placeholder)
        os.makedirs(output_dir, exist_ok=True)

        prompt = self._build_prompt(context)
        # H3: replay-mode runs must never resume an existing session so they
        # execute from scratch against the stored inputs.
        replay_mode: bool = bool(context.get("replay"))
        resume_session_id = None if replay_mode else await self._get_resumable_session(agent_id)

        if resume_session_id:
            session_id = resume_session_id
            logger.info("ClaudeCodeAdapter: resuming session %s for agent %s", session_id, agent_id)

        cmd = self._build_command(
            cli, resume_session_id, cfg, prompt, session_id=session_id, agent_api_tool=agent_api_tool_pattern(context)
        )
        logger.info("ClaudeCodeAdapter: agent %s model=%s", agent_id, cfg.get("model") or "<cli default>")
        env, workspace_dir = self._build_env(context)

        # GH#9992: redirect stderr to a sidecar file instead of an unread PIPE.
        # The run is detached (we return run_id immediately), so an unread PIPE
        # makes CLI errors invisible AND risks a >64KB-buffer deadlock that hangs
        # the child. A file fd drains to disk and is scanned in _status().
        stderr_file = _stderr_path(output_file)
        out_fh = open(output_file, "w", encoding="utf-8")
        err_fh = open(stderr_file, "w", encoding="utf-8")
        try:
            proc, workspace_dir = await spawn_with_workspace_retry(
                cmd,
                context=context,
                env=env,
                workspace_dir=workspace_dir,
                stdout=out_fh,
                stderr=err_fh,
                log_name="ClaudeCodeAdapter",
            )
        finally:
            out_fh.close()
            err_fh.close()

        run_id = f"{proc.pid}/{session_id}"
        logger.info(
            "ClaudeCodeAdapter: spawned PID %d session %s agent %s output=%s",
            proc.pid,
            session_id,
            agent_id,
            output_file,
        )

        state = self._build_state(
            proc, session_id, agent_id, output_file, stderr_file, timeout_sec, first_output_sec, stall_sec
        )
        with open(_state_path(output_dir, run_id), "w", encoding="utf-8") as fh:
            json.dump(state, fh)

        await self._store_session(agent_id, session_id)
        return run_id

    def _build_env(self, context: dict) -> tuple[dict, str | None]:
        """Build the child's environment and resolve its workspace_dir.

        Forwards the workspace dir (GH#9624 wake env vars for comment-driven
        wakes, GH#9623/GH#9789 the run-scoped LLC bearer token + API base).
        """
        workspace_dir: str | None = context.get("workspace_dir")
        env = {**os.environ, "LLC_INVOKE_CONTEXT": serialize_invoke_context(context)}
        if workspace_dir:
            env["AUTOBOT_WORKSPACE_DIR"] = workspace_dir
        wake_reason = context.get("wake_reason")
        if wake_reason:
            env["AUTOBOT_LLC_WAKE_REASON"] = wake_reason
        wake_comment_id = context.get("wake_comment_id")
        if wake_comment_id:
            env["AUTOBOT_LLC_WAKE_COMMENT_ID"] = wake_comment_id
        inject_agent_credentials(env, context)
        return env, workspace_dir

    def _build_state(
        self,
        proc,
        session_id: str,
        agent_id: str,
        output_file: str,
        stderr_file: str | None,
        timeout_sec: int,
        first_output_sec: int,
        stall_sec: int,
    ) -> dict:
        """Assemble the run's persisted state, including its psutil create_time
        (PR#16284 review) — the PID-reuse guard every later signal/status check
        verifies against before ever acting on this PID again. Reused by
        :class:`ClaudeCodeSubscriptionAdapter`, which has no stderr sidecar
        file (``stderr_file=None`` omits that key, matching its own shape).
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

    async def status(self, agent_config: dict, run_id: str) -> AdapterRunStatus:
        """Base status, plus how a finished run was billed (#20266)."""
        result = await super().status(agent_config, run_id)
        if not result.status.is_terminal() or (result.tokens_in is None and result.tokens_out is None):
            return result
        output_dir = agent_config.get("adapter_config", {}).get("output_dir", _DEFAULT_OUTPUT_DIR)
        state = self._load_state(self._state_path(output_dir, run_id), output_dir)
        output_file = state.get("output_file") if state else None
        return replace(result, billing=run_billing(output_file)) if output_file else result

    async def _status(self, agent_config: dict, run_id: str) -> AdapterRunStatus:
        """Detect provider rate-limiting on process exit (GH#9773); see ``_classify_exit``."""
        base = await super()._status(agent_config, run_id)
        mismatch = is_identity_mismatch(base)
        if mismatch:
            base = self._settle_identity_mismatch(agent_config, run_id, base)
        if base.status != LLCRunStatus.COMPLETED and not mismatch:
            return base
        state, output_file = self._load_output_state(agent_config, run_id)
        if not output_file:
            return self._log_mismatch_failure(run_id, base, mismatch)
        return await self._classify_exit(agent_config, run_id, base, mismatch, state, output_file)

    def _load_output_state(self, agent_config: dict, run_id: str) -> tuple:
        """Return ``(state, output_file)`` for a run; ``output_file`` is None when unknown."""
        output_dir = agent_config.get("adapter_config", {}).get("output_dir", _DEFAULT_OUTPUT_DIR)
        state = self._load_state(self._state_path(output_dir, run_id), output_dir)
        output_file: Optional[str] = state.get("output_file") if state else None
        return state, output_file

    async def _classify_exit(
        self,
        agent_config: dict,
        run_id: str,
        base: AdapterRunStatus,
        mismatch: bool,
        state: dict,
        output_file: str,
    ) -> AdapterRunStatus:
        """RATE_LIMITED is terminal; ``_await_adapter_completion`` raises ProviderRateLimited (GH#8204).

        A mismatch failure (no result event) still gets the rate-limit and invalid-session handling.
        Order: result -> rate-limit -> invalid-session -> error result -> mismatch fallback."""
        tail = read_output_tail(output_file)
        result_event, event_text = resolve_result_event(output_file, tail)
        if mismatch and base.status == LLCRunStatus.FAILED:
            # Settlement saw no result; one written since is not part of that observation (#21069).
            result_event, event_text = None, ""
        early = self._result_status(run_id, base, result_event, event_text)
        if early is not None:
            return early
        # GH#9992: some CLI rate-limit errors only reach the stderr sidecar.
        stderr_file: Optional[str] = state.get("stderr_file") if state else None
        stderr_tail = read_output_tail(stderr_file) if stderr_file else ""
        limited = self._scan_rate_limit(run_id, tail, event_text, stderr_tail)
        if limited is not None:
            return limited
        await self._maybe_clear_session(agent_config, run_id, tail, stderr_tail)
        return self._failed_result_or_base(run_id, base, mismatch, result_event)

    def _result_status(
        self, run_id: str, base: AdapterRunStatus, result_event: Optional[dict], event_text: str
    ) -> Optional[AdapterRunStatus]:
        """Clean success and auth-failure branches; None when the exit needs scanning."""
        # Clean success: skip keyword scan entirely to avoid false-positive
        # reclassification of runs whose transcript mentions rate-limit terms
        # incidentally (tool output, issue numbers, SHAs). GH#10220: attach token usage.
        if result_event is not None and not result_event.get("is_error") and result_event.get("subtype") == "success":
            tokens_in, tokens_out = extract_usage(result_event)
            return replace(base, tokens_in=tokens_in, tokens_out=tokens_out)
        # #20202: an expired/revoked login fails every run the same way; no retry helps.
        if is_failed_result_event(result_event) and is_auth_failure_output(event_text, result_event):
            return self._failed_status(run_id, AUTH_FAILED_REASON, result_event)
        return None

    @staticmethod
    def _scan_rate_limit(run_id: str, tail: str, event_text: str, stderr_tail: str) -> Optional[AdapterRunStatus]:
        """RATE_LIMITED when stdout tail, wide result text or stderr carry a rate-limit marker."""
        # event_text is the wide re-read when an oversized result line needed one: a marker
        # near the start of that line, or an error event before it, is outside the 4 KB tail.
        # Tool output in it cannot match: JSONL events count only through their error fields.
        if not (is_rate_limit_output(tail) or is_rate_limit_output(event_text) or is_rate_limit_output(stderr_tail)):
            return None
        logger.warning(
            "ClaudeCodeAdapter: rate-limit markers in output/stderr for run %s — signalling RATE_LIMITED",
            run_id,
        )
        return AdapterRunStatus(
            status=LLCRunStatus.RATE_LIMITED,
            error="provider rate-limited (detected in CLI output)",
        )

    async def _maybe_clear_session(self, agent_config: dict, run_id: str, tail: str, stderr_tail: str) -> None:
        """Drop an unresumable stored session id (#12683) and surface non-empty stderr."""
        # Dropping it degrades the next run to a fresh session instead of replaying a bad id.
        if _is_unresumable_session_output(stderr_tail) or _is_unresumable_session_output(tail):
            agent_id_for_clear: str = agent_config.get("agent_id", "")
            logger.warning(
                "ClaudeCodeAdapter: session for agent %s is not resumable — clearing stored id "
                "so the next heartbeat starts a fresh session (run %s)",
                agent_id_for_clear,
                run_id,
            )
            await self._clear_session(agent_id_for_clear)
        # The stderr PIPE was previously never drained; keep failed runs diagnosable.
        if stderr_tail.strip():
            logger.warning("ClaudeCodeAdapter: run %s stderr tail: %s", run_id, stderr_tail.strip()[-1000:])

    def _failed_result_or_base(
        self, run_id: str, base: AdapterRunStatus, mismatch: bool, result_event: Optional[dict]
    ) -> AdapterRunStatus:
        """#20202: ``is_error`` marks failure even when ``subtype`` says "success"."""
        if is_failed_result_event(result_event):
            reason = TURN_LIMIT_REASON if is_turn_limit_result(result_event) else ERROR_RESULT_REASON
            return self._failed_status(run_id, reason, result_event)
        return self._log_mismatch_failure(run_id, base, mismatch)

    @staticmethod
    def _log_mismatch_failure(run_id: str, base: AdapterRunStatus, mismatch: bool) -> AdapterRunStatus:
        """Log the identity-mismatch FAILED only once no result or recovery changed it (#21069)."""
        if mismatch and base.status == LLCRunStatus.FAILED:
            logger.error("ClaudeCodeAdapter: run %s failed: %s", run_id, base.error)
        return base

    def _settle_identity_mismatch(self, agent_config: dict, run_id: str, failed: AdapterRunStatus) -> AdapterRunStatus:
        """A reused PID ends the run FAILED unless its output holds a ``result`` event (#21069).

        With a result the process did finish and only its PID was reused, so the
        normal COMPLETED parse applies; without one, *failed* (FAILED, no usage) stands.
        """
        output_dir = agent_config.get("adapter_config", {}).get("output_dir", _DEFAULT_OUTPUT_DIR)
        state = self._load_state(self._state_path(output_dir, run_id), output_dir)
        output_file: Optional[str] = state.get("output_file") if state else None
        if output_file:
            result_event, _ = resolve_result_event(output_file, read_output_tail(output_file))
            if result_event is not None:
                return AdapterRunStatus(status=LLCRunStatus.COMPLETED)
        return failed

    @staticmethod
    def _failed_status(run_id: str, reason: str, result_event: dict | None) -> AdapterRunStatus:
        """FAILED status with a fixed *reason*, logged at ERROR so operators see it.

        Tokens the failed run spent are kept: a turn-limit run bills real usage.
        """
        logger.error("ClaudeCodeAdapter: run %s failed: %s", run_id, reason)
        tokens_in, tokens_out = extract_usage(result_event)
        return AdapterRunStatus(
            status=LLCRunStatus.FAILED, exit_code=1, error=reason, tokens_in=tokens_in, tokens_out=tokens_out
        )

    async def _post_cancel(self, agent_config: dict, run_id: str) -> None:
        """Clear the Redis resume session so the next run starts fresh (GH#9834)."""
        agent_id: str = agent_config.get("agent_id", "")
        if agent_id:
            await self._clear_session(agent_id)

    # Redis resume-session management (claude-specific) ---------------------
    async def _get_resumable_session(self, agent_id: str) -> Optional[str]:
        redis = await get_async_redis_client(database="main")
        if redis is None:
            return None
        key = _redis_session_key(agent_id)
        try:
            raw = await redis.get(key)
            if raw is None:
                return None
            data = json.loads(raw)
            if time.time() - data.get("stored_at", 0) > _SESSION_TTL_SECONDS:
                await redis.delete(key)
                return None
            return data.get("session_id")
        except Exception as exc:
            logger.warning("ClaudeCodeAdapter: Redis read error: %s", exc)
            return None

    async def _store_session(self, agent_id: str, session_id: str) -> None:
        redis = await get_async_redis_client(database="main")
        if redis is None:
            return
        payload = json.dumps({"session_id": session_id, "stored_at": time.time()})
        try:
            await redis.set(_redis_session_key(agent_id), payload, ex=_SESSION_TTL_SECONDS)
        except Exception as exc:
            logger.warning("ClaudeCodeAdapter: Redis write error: %s", exc)

    async def _clear_session(self, agent_id: str) -> None:
        redis = await get_async_redis_client(database="main")
        if redis is None:
            return
        try:
            await redis.delete(_redis_session_key(agent_id))
        except Exception as exc:
            logger.warning("ClaudeCodeAdapter: Redis delete error: %s", exc)
