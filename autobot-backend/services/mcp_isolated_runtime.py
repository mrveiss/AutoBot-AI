# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Isolated MCP bridge runtime (#3229)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.log_dir import temp_base
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.prometheus_metrics import get_metrics_manager
from autobot_shared.ssot_config import config
from autobot_shared.ssot_paths import ssot_project_root
from autobot_shared.subprocess_reap import kill_and_reap
from services.mcp_isolation_config import (
    RESULT_TOO_LARGE_CODE,
    RPC_LINE_LIMIT_BYTES,
    BridgePolicy,
    IsolationMode,
    policy_for,
)

logger = get_logger(__name__)

_JSONRPC = "2.0"
# Seconds a stopping worker gets after SIGTERM before SIGKILL, and a kill gets to be reaped (was a literal 3.0).
_STOP_GRACE_S = env_float_clamped("AUTOBOT_MCP_ISOLATED_STOP_GRACE_S", 3.0, min_v=0.1, max_v=60.0)
# Extra seconds the first request to a fresh worker gets: it is also waiting for the worker to import its bridge.
_START_ALLOWANCE_S = env_float_clamped("AUTOBOT_MCP_ISOLATED_START_ALLOWANCE_S", 60.0, min_v=0.0, max_v=600.0)
# How long the backend may take to read what goes with a call (#24191); on expiry the worker gets nothing.
_CALL_CONTEXT_TIMEOUT_S = env_float_clamped("AUTOBOT_MCP_CALL_CONTEXT_TIMEOUT_S", 15.0, min_v=0.1, max_v=120.0)
# Faults further apart than this do not add up, and a bridge turned off for too many of them is tried again.
_FAULT_WINDOW_S = env_float_clamped("AUTOBOT_MCP_ISOLATED_FAULT_WINDOW_S", 600.0, min_v=1.0, max_v=86400.0)
_WORKER_SCRIPT = str(Path(__file__).parent / "mcp_bridge_workers" / "worker_entrypoint.py")

_WORKER_ENV_ALLOW = frozenset(
    {
        "PATH",
        "PYTHONPATH",
        "AUTOBOT_BASE_DIR",
        "LANG",
        "LC_ALL",
        "HOME",
        "USER",
        "TMPDIR",
    }
)


def _resolve_run_jwt_secret() -> str:
    """Resolve the run-JWT signing secret to hand to a worker (#13265).

    Resolves ``RUN_JWT_SECRET`` ONLY — the dedicated run-JWT key — from the
    environment first and then from the SSOT config (which reads ``.env``, the
    same value by a different source).

    ``AUTOBOT_JWT_SECRET`` / ``config.jwt_secret`` are deliberately NOT consulted.
    That is the platform's user-session signing key: ``auth_middleware`` verifies
    user auth JWTs with it and ``slm_client`` mints service tokens with it.  The
    recipients here are ``filesystem_mcp``, ``browser_mcp`` and ``vnc_mcp`` — the
    bridges ``resolve_mode()`` forces into subprocess isolation precisely because
    they handle untrusted content.  Exporting the platform key into that child
    would let a compromised bridge read ``/proc/self/environ`` and forge session
    JWTs for any user or role: a full authentication bypass reached from the
    largest untrusted-input surface in the system.  A dedicated, separately
    rotatable secret is the only thing that may cross this boundary.

    The worker validates the run JWT it is handed per request, and verifying an
    HMAC requires the key.  The child's inherited environment is scrubbed to
    ``_WORKER_ENV_ALLOW``, so the secret is provisioned explicitly here — the
    same way cpu/mem/nofile limits are — rather than by widening that allow-list,
    which would also leak every other matching variable.  The run JWT itself is
    still passed per request and never via the environment.

    Returns an empty string when unset; the caller warns and spawns without it,
    and the worker then rejects isolated calls whenever enforcement is on.
    """
    return os.environ.get("RUN_JWT_SECRET", "") or config.run_jwt_secret or ""


class _RequestTooLarge(Exception):
    """The request is over the pipe's line limit; nothing was written."""


class _OutOfStep(ValueError):
    """A reply that does not answer the request just sent: the pipe can no longer be trusted."""


def _resolved_paths_env(inherited_pythonpath: str) -> Dict[str, str]:
    """The roots this process resolved, so a worker excludes and imports what this process does (#22474)."""
    root = ssot_project_root()  # project_root(), with the shared fallback
    return {
        "AUTOBOT_PROJECT_ROOT": str(root),
        "AUTOBOT_BASE_DIR": str(config.base_dir),
        "AUTOBOT_DATA_DIR": str(config.path.data_path),
        "AUTOBOT_WORKSPACES_DIR": config.path.workspaces_dir,  # where the worker may write; empty stays empty
        "TMPDIR": str(temp_base()),  # this process may have found it another way than by TMPDIR
        "PYTHONPATH": os.pathsep.join(filter(None, [str(root / "autobot-backend"), str(root), inherited_pythonpath])),
    }


class IsolatedBridgeClient:
    """Client for a single bridge running as a subprocess worker."""

    def __init__(self, bridge: str, policy: BridgePolicy) -> None:
        """Initialise with bridge module name and policy."""
        self._bridge = bridge
        self._policy = policy
        self._proc = None
        self._lock = asyncio.Lock()
        self._req_id = 0
        self._restart_count = 0
        self._last_restart_ts = 0.0
        self._permanently_failed = False
        self._crashed = False  # a discarded worker still counts against the restart budget
        self._last_fault_ts = float("-inf")
        self._fresh = False  # no reply yet from the current worker

    def _build_worker_env(self) -> Dict[str, str]:
        """Build the scrubbed child environment for a worker subprocess.

        Inherited variables are filtered to ``_WORKER_ENV_ALLOW``; everything the
        worker actually needs is set explicitly below.
        """
        env = {k: v for k, v in os.environ.items() if k in _WORKER_ENV_ALLOW}
        env["MCP_WORKER_CPU_SECONDS"] = str(self._policy.cpu_seconds)
        env["MCP_WORKER_MEM_MB"] = str(self._policy.memory_mb)
        env["MCP_WORKER_NOFILE"] = str(self._policy.nofile)
        env["MCP_WORKER_LOG_LEVEL"] = config.log_level
        env.update(_resolved_paths_env(env.get("PYTHONPATH", "")))
        # #13265: without the signing secret the worker cannot verify the run JWT
        # it receives, and MCP_RUN_JWT_ENFORCE=1 would reject every isolated call.
        # Only the dedicated run-JWT key may cross this boundary — never the
        # platform user-session key (see _resolve_run_jwt_secret).
        run_jwt_secret = _resolve_run_jwt_secret()
        if run_jwt_secret:
            env["RUN_JWT_SECRET"] = run_jwt_secret
        else:
            logger.warning(
                "mcp_isolation: no run-JWT signing secret resolved for bridge %s — "
                "isolated calls will be rejected if MCP_RUN_JWT_ENFORCE is set",
                self._bridge,
            )
        return env

    async def start(self) -> None:
        """Spawn the worker subprocess with scrubbed env."""
        if self._proc is not None and self._proc.returncode is None:
            return
        if self._permanently_failed:
            raise RuntimeError("bridge " + self._bridge + " exceeded restart_max")

        env = self._build_worker_env()

        logger.info(
            "mcp_isolation: spawning worker bridge=%s cpu=%ss mem=%sMB nofile=%s",
            self._bridge,
            self._policy.cpu_seconds,
            self._policy.memory_mb,
            self._policy.nofile,
        )
        self._proc = await asyncio.create_subprocess_exec(
            sys.executable,
            _WORKER_SCRIPT,
            self._bridge,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=None,  # inherited: an unread pipe would fill and stall the worker (#22474)
            limit=RPC_LINE_LIMIT_BYTES,
            env=env,
            start_new_session=True,
        )
        self._last_restart_ts = time.monotonic()
        self._fresh = True
        metrics = get_metrics_manager()
        metrics.set_mcp_worker_uptime(self._bridge, 0.0)
        metrics.set_mcp_worker_permanently_failed(self._bridge, False)

    async def stop(self) -> None:
        """Send shutdown RPC then terminate if still alive."""
        if self._proc is None:
            return
        try:
            await self._raw_request({"method": "shutdown"}, timeout=2.0)
        except Exception:
            logger.debug("mcp_isolation: bridge %s did not answer shutdown", self._bridge, exc_info=True)
        if self._proc.returncode is None:
            await kill_and_reap(self._proc, terminate_first=True, bounded=True, grace=_STOP_GRACE_S)
        self._proc = None

    async def _ensure_alive(self) -> None:
        """Restart worker if it died or was discarded after a fault; honour circuit breaker."""
        if time.monotonic() - self._last_fault_ts > _FAULT_WINDOW_S:
            self._restart_count = 0
            self._permanently_failed = False
        elif self._permanently_failed:  # refused without counting, so that the window can run out
            raise RuntimeError("bridge " + self._bridge + " crash loop")
        exited = self._proc is not None and self._proc.returncode is not None
        if self._proc is None or exited:
            if exited or self._crashed:
                self._crashed = False
                logger.warning("mcp_isolation: bridge %s worker was lost, restarting", self._bridge)
                self._restart_count += 1
                self._last_fault_ts = time.monotonic()
                metrics = get_metrics_manager()
                metrics.record_mcp_worker_restart(self._bridge, self._restart_count)

                # Record crash interval if we had a previous restart
                if self._last_restart_ts > 0:
                    crash_interval = time.monotonic() - self._last_restart_ts
                    metrics.record_mcp_worker_crash_interval(self._bridge, crash_interval)

                if self._restart_count > self._policy.restart_max:
                    self._permanently_failed = True
                    metrics.record_mcp_restart_budget_exhaustion(self._bridge)
                    metrics.set_mcp_worker_permanently_failed(self._bridge, True)
                    logger.error(
                        "mcp_isolation: bridge %s exceeded restart_max (%s), entering permanent failure",
                        self._bridge,
                        self._policy.restart_max,
                    )
                    raise RuntimeError("bridge " + self._bridge + " crash loop")
            await self.start()

    async def _next_id(self):
        """Return next monotonic request id (must be called with lock held)."""
        self._req_id += 1
        return self._req_id

    async def _discard_worker(self, *, crashed: bool) -> None:
        """Kill the worker and forget it, so nothing it has yet to say reaches a later request."""
        proc, self._proc = self._proc, None
        self._crashed = self._crashed or crashed
        if proc is not None and proc.returncode is None:
            await asyncio.shield(kill_and_reap(proc, bounded=True, grace=_STOP_GRACE_S))

    async def _exchange(self, req, timeout):
        """:meth:`_raw_request`, discarding the worker whenever the pipe's state is no longer known."""
        if self._fresh:
            timeout += _START_ALLOWANCE_S
        try:
            resp = await self._raw_request(req, timeout=timeout)
            self._fresh = False
            return resp
        except _RequestTooLarge:
            raise
        except asyncio.CancelledError:
            await self._discard_worker(crashed=False)
            raise
        except Exception:
            await self._discard_worker(crashed=True)
            raise

    async def _raw_request(self, req, timeout=config.timeout.mcp_call):
        """Send one JSON-RPC request and await the response line that carries its id."""
        assert self._proc is not None and self._proc.stdin is not None
        assert self._proc.stdout is not None
        req_id = await self._next_id()
        line = (json.dumps({"jsonrpc": _JSONRPC, "id": req_id, **req}) + "\n").encode("utf-8")
        if len(line) > RPC_LINE_LIMIT_BYTES:
            raise _RequestTooLarge()
        self._proc.stdin.write(line)
        try:  # one limit for the write and the reply: the lock is held for both
            raw = await asyncio.wait_for(self._drain_and_read(), timeout=timeout)
        except asyncio.TimeoutError:
            raise TimeoutError("bridge " + self._bridge + " did not respond within " + str(timeout) + "s")
        if not raw:
            raise EOFError("bridge " + self._bridge + " closed stdout")
        resp = json.loads(raw.decode("utf-8"))
        if not isinstance(resp, dict) or resp.get("id") != req_id:
            raise _OutOfStep("bridge " + self._bridge + " answered another request")
        if "result" not in resp and "error" not in resp:
            raise _OutOfStep("bridge " + self._bridge + " answered with neither a result nor an error")
        return resp

    async def _drain_and_read(self) -> bytes:
        await self._proc.stdin.drain()
        return await self._proc.stdout.readline()

    def _failure(self, message: str, *, may_have_run: bool = False) -> Dict[str, Any]:
        """A failed call; *may_have_run* when the tool may have run although no result came back."""
        failed = {"success": False, "result": message, "bridge": self._bridge}
        return {**failed, "may_have_run": True} if may_have_run else failed

    async def _await_start(self, tool_name: str, timeout: float) -> Dict[str, Any] | None:
        """Ping a fresh worker, which answers once its bridge is loaded; the failed call when it does not."""
        try:
            await self._exchange({"method": "ping"}, timeout)
        except (TimeoutError, EOFError, ValueError, OSError) as exc:
            logger.error("mcp_isolation: bridge %s did not start: %s", self._bridge, type(exc).__name__)
            get_metrics_manager().set_mcp_circuit_breaker_activated(self._bridge, True)
            return self._failure(f"{tool_name}: the tool's worker did not start")
        return None

    async def _read_context(self, tool_name: str, read: Callable[[], Awaitable[Dict[str, Any]]]) -> Dict[str, Any]:
        """What goes with the call; empty when it is not read in time, so what needs it refuses."""
        try:
            return await asyncio.wait_for(read(), timeout=_CALL_CONTEXT_TIMEOUT_S)
        except asyncio.TimeoutError:
            logger.error("mcp_isolation: the call context of %s was not read in time", tool_name)
            return {}

    async def _prepare(
        self,
        tool_name: str,
        params: Dict[str, Any],
        timeout: float,
        call_context: Callable[[], Awaitable[Dict[str, Any]]] | None,
        recheck: Callable[[], Awaitable[Dict[str, Any] | None]] | None,
    ) -> Dict[str, Any] | None:
        """The steps between the lock and the write; a result here ends the call without sending it."""
        if (call_context or recheck) and self._fresh:
            if failed := await self._await_start(tool_name, timeout):
                return failed
        if call_context:
            params["call_context"] = await self._read_context(tool_name, call_context)
        if recheck is None:
            return None
        try:
            return await asyncio.wait_for(recheck(), timeout=_CALL_CONTEXT_TIMEOUT_S)
        except asyncio.TimeoutError:
            return {**self._failure(f"{tool_name}: the caller's role could not be checked"), "denied": True}

    async def call_tool(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        timeout: float = config.timeout.mcp_call,
        run_jwt: str | None = None,
        workspace_claim: Dict[str, str] | None = None,
        caller: Dict[str, str] | None = None,
        call_context: Callable[[], Awaitable[Dict[str, Any]]] | None = None,
        recheck: Callable[[], Awaitable[Dict[str, Any] | None]] | None = None,
    ) -> Dict[str, Any]:
        """Invoke a tool on the isolated bridge.

        Args:
            tool_name: MCP tool to invoke.
            arguments: Tool arguments dict.
            timeout: Per-request timeout in seconds.
            run_jwt: Optional run-scoped JWT (minted by ``services.run_jwt``).
                When provided, it is forwarded in the RPC params so the worker
                can validate it before dispatching the tool.  Workers that have
                JWT enforcement enabled will reject calls with an invalid or
                missing token.
            workspace_claim: The chat whose own workspace the call may use, checked by the dispatcher (#22474).
            caller: The ``role`` the dispatcher judged; the worker refuses a call without it.
            call_context: Reads what the worker needs from the backend, just before the request is sent; a fresh
                worker is waited for first, so its start does not come between the read and the call (#24191).
            recheck: Asked last, after any wait for the worker: a result it returns is the call's (#22474).
        """
        async with self._lock:
            await self._ensure_alive()
            params: Dict[str, Any] = {"tool": tool_name, "arguments": arguments}
            if run_jwt:
                params["run_jwt"] = run_jwt
            if workspace_claim:
                params["workspace_claim"] = workspace_claim
            if caller:
                params["caller"] = caller
            if stopped := await self._prepare(tool_name, params, timeout, call_context, recheck):
                return stopped
            try:
                resp = await self._exchange({"method": "call", "params": params}, timeout)
            except _RequestTooLarge:
                return self._failure(f"{tool_name}: the request is too large")
            except (TimeoutError, EOFError, ValueError, OSError) as exc:
                logger.error(
                    "mcp_isolation: bridge %s transport error: %s",
                    self._bridge,
                    type(exc).__name__,
                )
                metrics = get_metrics_manager()
                metrics.set_mcp_circuit_breaker_activated(self._bridge, True)
                lost = f"{tool_name}: the tool's worker did not answer; the call may have run"
                return self._failure(lost, may_have_run=True)

            if "error" in resp:
                metrics = get_metrics_manager()
                metrics.set_mcp_circuit_breaker_activated(self._bridge, True)
                lost = resp["error"].get("code") == RESULT_TOO_LARGE_CODE
                return self._failure(resp["error"].get("message", "bridge error"), may_have_run=lost)
            return {
                "success": True,
                "result": resp.get("result"),
                "bridge": self._bridge,
            }

    async def health_check(self) -> bool:
        """Return True if worker responds to a ping RPC within 2 seconds."""
        async with self._lock:
            try:
                await self._ensure_alive()
                resp = await self._exchange({"method": "ping"}, 2.0)
                return bool(resp.get("result", {}).get("pong"))
            except Exception as exc:
                logger.warning(
                    "mcp_isolation: bridge %s health check failed: %s",
                    self._bridge,
                    type(exc).__name__,
                )
                return False


class IsolatedBridgeRegistry:
    """Singleton registry of IsolatedBridgeClient per bridge name."""

    def __init__(self) -> None:
        """Initialise empty registry."""
        self._clients = {}
        self._lock = asyncio.Lock()

    async def get_or_create(self, bridge):
        """Return an isolated client if the bridge policy requires isolation."""
        policy = policy_for(bridge)
        if policy.mode == IsolationMode.INPROCESS:
            return None
        async with self._lock:
            client = self._clients.get(bridge)
            if client is None:
                client = IsolatedBridgeClient(bridge, policy)
                self._clients[bridge] = client
            return client

    async def shutdown_all(self) -> None:
        """Stop every managed worker; used on backend graceful shutdown."""
        async with self._lock:
            for client in self._clients.values():
                try:
                    await client.stop()
                except Exception as exc:
                    logger.warning("mcp_isolation: stop failed: %s", exc)
            self._clients.clear()


_registry = None


def get_isolated_registry():
    """Return the module-level IsolatedBridgeRegistry singleton."""
    global _registry
    if _registry is None:
        _registry = IsolatedBridgeRegistry()
    return _registry
