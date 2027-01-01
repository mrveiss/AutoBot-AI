# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Secure Sandbox Executor

Integration module for executing commands in the enhanced Docker sandbox
with advanced security features.
"""

import asyncio
import json
import os
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Tuple

from services.tool_output_filter import _dedup_consecutive, _strip_ansi

try:
    # docker SDK is an optional runtime dep; required for the sandbox
    # executor itself but the api/sandbox.py router and other importers
    # need this module to load cleanly (#6667). When docker is missing,
    # SecureSandboxExecutor raises an informative error on first use via
    # the docker_client check at runtime.
    import docker
    from docker.errors import DockerException, ImageNotFound

    DOCKER_SDK_AVAILABLE = True
except ImportError:
    DOCKER_SDK_AVAILABLE = False
    docker = None  # type: ignore[assignment]

    class DockerException(Exception):  # type: ignore[no-redef]
        """Stub raised when docker SDK is not installed."""

    class ImageNotFound(DockerException):  # type: ignore[no-redef]
        """Stub raised when docker SDK is not installed."""


from autobot_shared.container_hardening import CPU_PERIOD_US, hardening_kwargs
from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.singleton_factory import lazy_optional_singleton
from autobot_shared.ssot_config import config as _ssot_config
from constants.ttl_constants import TTL_1_HOUR

logger = get_logger(__name__)

# GH#11568: default timeout for compose-tool sandbox execution.
CODEEXEC_TIMEOUT_SECONDS: int = env_int("AUTOBOT_CODEEXEC_TIMEOUT_SECONDS", default=120)


class SandboxSecurityLevel(Enum):
    """Security levels for sandbox execution"""

    LOW = "low"  # Permissive, for trusted operations
    MEDIUM = "medium"  # Balanced security and functionality
    HIGH = "high"  # Maximum isolation and restrictions


class SandboxExecutionMode(Enum):
    """Execution modes for different use cases"""

    COMMAND = "command"  # Single command execution
    SCRIPT = "script"  # Script file execution
    INTERACTIVE = "interactive"  # Interactive session
    BATCH = "batch"  # Batch command execution


@dataclass
class SandboxConfig:
    """Configuration for sandbox execution"""

    security_level: SandboxSecurityLevel = SandboxSecurityLevel.HIGH
    execution_mode: SandboxExecutionMode = SandboxExecutionMode.COMMAND
    timeout: int = field(default_factory=lambda: int(_ssot_config.timeout.sandbox))  # AUTOBOT_SANDBOX_TIMEOUT
    memory_limit: str = "512m"
    cpu_limit: float = 1.0
    enable_monitoring: bool = True
    enable_network: bool = False
    allowed_commands: List[str] | None = None
    blocked_commands: List[str] | None = None
    environment: Dict[str, str] | None = None
    volumes: Dict[str, Dict[str, str]] | None = None


@dataclass
class SandboxResult:
    """Result of sandbox execution"""

    success: bool
    exit_code: int
    stdout: str
    stderr: str
    execution_time: float
    container_id: str
    security_events: List[Dict[str, Any]]
    resource_usage: Dict[str, Any]
    metadata: Dict[str, Any]


class SecureSandboxExecutor:
    """
    Advanced secure sandbox executor using Docker with enhanced security features.

    Features:
    - Multi-level security isolation
    - Resource usage monitoring
    - Command validation and filtering
    - Security event logging
    - Network isolation controls
    - File system restrictions
    """

    def __init__(self, docker_client: "docker.DockerClient | None" = None):
        """Initialize secure sandbox executor with Docker client and Redis monitoring."""
        self.logger = get_logger(f"{__name__}.{self.__class__.__name__}")

        # Docker client — fail informatively if SDK is missing (#6667)
        if not DOCKER_SDK_AVAILABLE:
            raise DockerException(
                "docker SDK not installed; install with `pip install docker` to enable " "the secure sandbox executor."
            )

        try:
            self.docker_client = docker_client or docker.from_env()
            self.logger.info("Docker client initialized")
        except DockerException as e:
            self.logger.error("Failed to initialize Docker client: %s", e)
            raise

        # Redis for monitoring and coordination
        self.redis_client = get_redis_client(async_client=False)

        # Container management
        self.active_containers: Dict[str, str] = {}
        self.container_prefix = "autobot-sandbox-"

        # Security monitoring
        self.security_events_key = "autobot:sandbox:security:events:"
        self.metrics_key = "autobot:sandbox:metrics:"

        # Ensure sandbox image is available
        self._ensure_sandbox_image()

    def _ensure_sandbox_image(self):
        """Ensure the secure sandbox image is available"""
        image_name = "autobot/secure-sandbox:latest"

        try:
            self.docker_client.images.get(image_name)
            self.logger.info("Sandbox image %s is available", image_name)
        except ImageNotFound:
            self.logger.warning("Sandbox image %s not found, building...", image_name)
            # In production, this would trigger a build process
            # For now, we'll use the basic sandbox image as fallback
            try:
                self.docker_client.images.pull("alpine:3.18")
                self.logger.info("Using alpine:3.18 as fallback sandbox image")
            except Exception as e:
                self.logger.error("Failed to pull fallback image: %s", e)
                raise

    def _create_validation_failure_result(self, command: str | List[str], container_id: str) -> SandboxResult:
        """
        Create a SandboxResult for command validation failure.

        Issue #281: Extracted helper for validation failure result building.

        Args:
            command: Command that failed validation
            container_id: Container identifier

        Returns:
            SandboxResult indicating validation failure
        """
        return SandboxResult(
            success=False,
            exit_code=-1,
            stdout="",
            stderr="Command validation failed",
            execution_time=0,
            container_id=container_id,
            security_events=[
                {
                    "type": "command_blocked",
                    "command": str(command),
                    "reason": "Failed security validation",
                }
            ],
            resource_usage={},
            metadata={"validation_failed": True},
        )

    def _create_execution_error_result(self, error: Exception, start_time: float, container_id: str) -> SandboxResult:
        """
        Create a SandboxResult for execution errors.

        Extracted from execute_command() to reduce function length. Issue #620.

        Args:
            error: The exception that occurred
            start_time: Execution start timestamp
            container_id: Container identifier

        Returns:
            SandboxResult indicating execution error
        """
        return SandboxResult(
            success=False,
            exit_code=-1,
            stdout="",
            stderr=str(error),
            execution_time=time.time() - start_time,
            container_id=container_id,
            security_events=[],
            resource_usage={},
            metadata={"error": str(error)},
        )

    def _execute_container_with_timeout(self, container, config: SandboxConfig) -> Tuple[int, str, str, Dict[str, Any]]:
        """
        Execute container and collect raw output data. Issue #620.

        Args:
            container: Docker container instance
            config: Sandbox configuration

        Returns:
            Tuple of (exit_code, stdout, stderr, resource_usage)
        """
        container.start()
        try:
            exit_code = container.wait(timeout=config.timeout)["StatusCode"]
        except Exception:
            container.kill()
            exit_code = -9

        # Fetch each stream separately: docker-py demuxes non-tty non-stream
        # logs itself (headers stripped, streams merged), so a combined fetch
        # can never be split afterwards (GH#11629). The daemon filters
        # server-side when only one of stdout/stderr is requested.
        stdout_raw = container.logs(stdout=True, stderr=False, stream=False)
        stderr_raw = container.logs(stdout=False, stderr=True, stream=False)
        stdout_logs, stderr_logs = self._parse_logs(stdout_raw, stderr_raw)
        stats = container.stats(stream=False)
        resource_usage = self._parse_resource_usage(stats)

        return exit_code, stdout_logs, stderr_logs, resource_usage

    def _build_sandbox_result(
        self,
        exit_code: int,
        stdout: str,
        stderr: str,
        execution_time: float,
        container_id: str,
        security_events: List[Dict[str, Any]],
        resource_usage: Dict[str, Any],
        config: SandboxConfig,
    ) -> SandboxResult:
        """
        Build SandboxResult from execution data. Issue #620.

        Args:
            exit_code: Container exit code
            stdout: Standard output
            stderr: Standard error
            execution_time: Total execution time
            container_id: Container identifier
            security_events: Collected security events
            resource_usage: Resource usage metrics
            config: Sandbox configuration

        Returns:
            SandboxResult with execution details
        """
        return SandboxResult(
            success=(exit_code == 0),
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            execution_time=execution_time,
            container_id=container_id,
            security_events=security_events,
            resource_usage=resource_usage,
            metadata={
                "security_level": config.security_level.value,
                "execution_mode": config.execution_mode.value,
            },
        )

    async def _run_container_and_collect_results(
        self,
        container,
        container_id: str,
        config: SandboxConfig,
        start_time: float,
    ) -> SandboxResult:
        """
        Run container, wait for completion, and collect results. Issue #620.

        Args:
            container: Docker container instance
            container_id: Container identifier
            config: Sandbox configuration
            start_time: Execution start timestamp

        Returns:
            SandboxResult with execution details
        """
        if config.enable_monitoring:
            asyncio.create_task(self._monitor_container(container.id, container_id))

        (
            exit_code,
            stdout,
            stderr,
            resource_usage,
        ) = self._execute_container_with_timeout(container, config)
        security_events = await self._collect_security_events(container_id)
        execution_time = time.time() - start_time

        result = self._build_sandbox_result(
            exit_code,
            stdout,
            stderr,
            execution_time,
            container_id,
            security_events,
            resource_usage,
            config,
        )
        await self._log_execution_metrics(container_id, result)
        return result

    async def execute_command(self, command: str | List[str], config: SandboxConfig | None = None) -> SandboxResult:
        """
        Execute a command in the secure sandbox.

        Issue #281: Refactored from 111 lines to use extracted helper methods.

        Args:
            command: Command to execute (string or list)
            config: Sandbox configuration

        Returns:
            SandboxResult with execution details
        """
        config = config or SandboxConfig()
        container_id = f"{self.container_prefix}{uuid.uuid4().hex[:8]}"
        start_time = time.time()

        self.logger.info("Executing command in sandbox: %s", command)

        try:
            # Validate command
            if not self._validate_command(command, config):
                # Issue #281: uses helper
                return self._create_validation_failure_result(command, container_id)

            # Prepare container configuration
            container_config = self._prepare_container_config(command, config)

            # Create and start container
            container = self.docker_client.containers.create(**container_config)
            self.active_containers[container_id] = container.id

            # Issue #281: uses helper
            return await self._run_container_and_collect_results(container, container_id, config, start_time)

        except Exception as e:
            self.logger.error("Sandbox execution error: %s", e)
            return self._create_execution_error_result(e, start_time, container_id)
        finally:
            await self._cleanup_container(container_id)

    async def execute_script(
        self,
        script_content: str,
        language: str = "bash",
        config: SandboxConfig | None = None,
    ) -> SandboxResult:
        """
        Execute a script in the secure sandbox.

        Args:
            script_content: Script content to execute
            language: Script language (bash, python, etc.)
            config: Sandbox configuration

        Returns:
            SandboxResult with execution details
        """
        config = config or SandboxConfig(execution_mode=SandboxExecutionMode.SCRIPT)

        # Sanitize language for safe temp file suffix (#1721)
        safe_lang = "".join(c for c in language if c.isalnum()) or "sh"

        # Create temporary script file
        with tempfile.NamedTemporaryFile(mode="w", suffix=f".{safe_lang}", delete=False) as f:
            f.write(script_content)
            script_path = f.name

        try:
            # Determine interpreter
            interpreters = {
                "bash": "/bin/bash",
                "sh": "/bin/sh",
                "python": "/usr/bin/python3",
                "python3": "/usr/bin/python3",
            }

            interpreter = interpreters.get(language, "/bin/sh")
            command = [interpreter, script_path]

            # Execute script
            result = await self.execute_command(command, config)

            return result

        finally:
            # Clean up script file
            # Issue #358 - avoid blocking
            try:
                await asyncio.to_thread(os.unlink, script_path)
            except Exception as e:
                self.logger.debug("Failed to cleanup script file %s: %s", script_path, e)

    def _codeexec_config(self, timeout: int) -> "SandboxConfig":
        """Build the HIGH-security, no-network sandbox config for compose (GH#11568)."""
        return SandboxConfig(
            security_level=SandboxSecurityLevel.HIGH,
            execution_mode=SandboxExecutionMode.SCRIPT,
            enable_network=False,
            timeout=timeout,
        )

    @staticmethod
    def _demux_frames(buf: bytes) -> "Tuple[bytes, bytes]":
        """Strip Docker's 8-byte stdout/stderr multiplexing headers (GH#11568 BLOCKER-3).

        A non-tty ``attach_socket`` yields framed output: an 8-byte header
        ``[stream(1)][000][size BE(4)]`` followed by ``size`` payload bytes. This
        returns ``(decoded_stdout_payload, remaining_incomplete_bytes)``.
        """
        out = b""
        while len(buf) >= 8:
            size = int.from_bytes(buf[4:8], "big")
            if len(buf) < 8 + size:
                break
            stream_type = buf[0]
            payload = buf[8 : 8 + size]
            if stream_type == 1:  # stdout only; stderr(2) is diagnostics, not RPC
                out += payload
            buf = buf[8 + size :]
        return out, buf

    async def _pump_broker_io(self, container, broker: Any, script_out: "list[str]") -> None:
        """Drive the shim RPC loop: read stdout lines, reply on stdin (GH#11568).

        Reads Docker's multiplexed frames from the attach socket, demuxes stdout,
        and line-splits it. Lines prefixed with ``RPC_SENTINEL`` are shim -> broker
        JSON-RPC requests (reply written back to stdin); every other line is the
        script's own output and is appended to *script_out* so the RPC framing
        never pollutes the returned result (GH#11613). Budget exhaustion aborts
        the container via teardown. A final result written without a trailing
        newline is flushed from the residual ``line_buf`` once recv() hits EOF
        (GH#11663), instead of being silently dropped.
        """
        sock = container.attach_socket(params={"stdin": 1, "stdout": 1, "stream": 1})
        stream = getattr(sock, "_sock", sock)
        raw_buf = b""
        line_buf = b""
        while True:
            chunk = await asyncio.to_thread(stream.recv, 4096)
            if not chunk:
                break
            raw_buf += chunk
            decoded, raw_buf = self._demux_frames(raw_buf)
            line_buf += decoded
            aborted, line_buf = await self._drain_lines(stream, broker, line_buf, container, script_out)
            if aborted:
                return
        self._flush_residual_line(line_buf, script_out)

    @staticmethod
    def _flush_residual_line(line_buf: bytes, script_out: "list[str]") -> None:
        """Flush a trailing-newline-less final line to *script_out* on pump EOF (GH#11663).

        The recv loop only emits complete ``\\n``-terminated lines via
        ``_drain_lines``; a script that writes its final result without a
        trailing newline (e.g. ``sys.stdout.write(json.dumps(r))``) leaves that
        content stranded in ``line_buf`` once ``recv()`` returns empty (EOF).
        Without this flush the result is silently lost. An unresolved
        sentinel-prefixed residual (an RPC call that never got its terminating
        newline) is discarded rather than surfaced as script output.
        """
        from chat_workflow.code_exec.protocol import RPC_SENTINEL_BYTES  # lazy

        if line_buf and not line_buf.startswith(RPC_SENTINEL_BYTES):
            script_out.append(line_buf.decode("utf-8", errors="replace"))

    async def _drain_lines(
        self, stream, broker: Any, line_buf: bytes, container, script_out: "list[str]"
    ) -> "Tuple[bool, bytes]":
        """Route complete lines: sentinel -> broker RPC, others -> *script_out*.

        The sentinel is a MUX separator, not an auth token: a script CAN forge a
        sentinel-prefixed line, but ``broker.handle_line`` re-validates every call
        against the injectable allowlist + forbidden_work + per-run budget, so a
        forged call is exactly equivalent to calling the shim it already has —
        it gains nothing (GH#11613 security review).
        """
        from chat_workflow.code_exec.protocol import RPC_SENTINEL_BYTES  # lazy

        while b"\n" in line_buf:
            raw, line_buf = line_buf.split(b"\n", 1)
            if not raw.startswith(RPC_SENTINEL_BYTES):
                script_out.append(raw.decode("utf-8", errors="replace"))
                continue
            payload = raw[len(RPC_SENTINEL_BYTES) :].decode("utf-8", errors="replace")
            reply = await broker.handle_line(payload)
            await asyncio.to_thread(stream.sendall, (reply + "\n").encode("utf-8"))
            if broker.budget_exhausted:
                await asyncio.to_thread(container.kill)
                return True, line_buf
        return False, line_buf

    async def execute_with_stdio_broker(
        self,
        script_content: str,
        shim_src: str,
        broker: Any,
        timeout: int,
        run_id: str,
    ) -> "SandboxResult":
        """Execute *script_content* driving shim RPC through *broker* (GH#11568).

        The combined source (shim + user script) runs inside the sandbox at HIGH
        security with no network; ``broker`` is the live server-side capability
        channel that re-validates and dispatches every shim call (design §3). The
        source is delivered via a mounted file (not argv) to avoid ARG_MAX limits.

        Returns:
            SandboxResult from the sandbox executor.
        """
        combined = shim_src + "\n\n" + script_content
        cfg = self._codeexec_config(timeout)
        self.logger.debug("execute_with_stdio_broker run_id=%s timeout=%d", run_id, timeout)
        return await self._run_broker_script(combined, cfg, broker)

    def _write_script_file(self, combined: str) -> str:
        """Persist the combined source to a host temp file for read-only mounting."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False, encoding="utf-8") as f:
            f.write(combined)
            return f.name

    async def _run_broker_script(self, combined: str, cfg: "SandboxConfig", broker: Any) -> "SandboxResult":
        """Run the combined script (via mounted file) with a duplex broker pump (GH#11568)."""
        container_id = f"{self.container_prefix}{uuid.uuid4().hex[:8]}"
        start_time = time.time()
        script_path = self._write_script_file(combined)
        guest_path = "/sandbox/compose_script.py"
        try:
            cc = self._prepare_container_config(["/usr/bin/python3", guest_path], cfg)
            cc["stdin_open"] = True
            cc.setdefault("volumes", {})[script_path] = {"bind": guest_path, "mode": "ro"}
            container = self.docker_client.containers.create(**cc)
            self.active_containers[container_id] = container.id
            container.start()
            script_out: list[str] = []
            await self._pump_broker_io(container, broker, script_out)
            return await self._collect_broker_results(container, container_id, cfg, start_time, "\n".join(script_out))
        except Exception as e:  # noqa: BLE001
            self.logger.error("Broker script execution error: %s", e)
            return self._create_execution_error_result(e, start_time, container_id)
        finally:
            await self._cleanup_container(container_id)
            await asyncio.to_thread(self._safe_unlink, script_path)

    @staticmethod
    def _safe_unlink(path: str) -> None:
        """Best-effort removal of a host temp file."""
        try:
            os.unlink(path)
        except OSError:
            pass

    async def _collect_broker_results(
        self, container, container_id: str, cfg: "SandboxConfig", start_time: float, script_stdout: str
    ) -> "SandboxResult":
        """Wait for an already-started broker container, then collect results (GH#11568 BLOCKER-2).

        Unlike ``_run_container_and_collect_results`` this never calls ``start()``
        again (the pump already started the container) — avoiding a 409 Conflict.
        The result stdout is *script_stdout* — the non-RPC output the pump captured
        live (GH#11613) — not ``container.logs()``, which interleaves the RPC frames.
        """
        try:
            exit_code = await asyncio.to_thread(lambda: container.wait(timeout=cfg.timeout)["StatusCode"])
        except Exception:  # noqa: BLE001
            await asyncio.to_thread(container.kill)
            exit_code = -9
        logs = await asyncio.to_thread(lambda: container.logs(stdout=False, stderr=True, stream=False))
        # logs holds stderr only (stdout=False); result stdout comes from the
        # pump-captured script_stdout, not logs (GH#11613).
        _, stderr_logs = self._parse_logs(b"", logs)
        security_events = await self._collect_security_events(container_id)
        result = self._build_sandbox_result(
            exit_code, script_stdout, stderr_logs, time.time() - start_time, container_id, security_events, {}, cfg
        )
        await self._log_execution_metrics(container_id, result)
        return result

    def _validate_command(self, command: str | List[str], config: SandboxConfig) -> bool:
        """Validate command against security policies."""
        command_parts = command.split() if isinstance(command, str) else command

        if not command_parts:
            return False

        command_name = command_parts[0]

        if self._is_command_blocked(command_name, config):
            return False

        if config.security_level == SandboxSecurityLevel.HIGH:
            if not self._is_command_allowed(command_name, config):
                return False

        return True

    def _is_command_blocked(self, command_name: str, config: SandboxConfig) -> bool:
        """Check if a command is in the blocked list. Issue #620."""
        default_blocked = [
            "sudo",
            "su",
            "doas",
            "mount",
            "umount",
            "iptables",
            "netfilter",
            "docker",
            "podman",
            "systemctl",
            "service",
            "reboot",
            "shutdown",
            "halt",
        ]

        blocked = config.blocked_commands or default_blocked
        if command_name in blocked:
            self.logger.warning("Command blocked by security policy: %s", command_name)
            return True
        return False

    def _is_command_allowed(self, command_name: str, config: SandboxConfig) -> bool:
        """Check if a command is in the whitelist for high security mode. Issue #620."""
        default_allowed = [
            "bash",
            "sh",
            "python3",
            "python",
            "ls",
            "cat",
            "echo",
            "grep",
            "sed",
            "awk",
            "find",
            "which",
            "env",
            "printenv",
        ]

        allowed = config.allowed_commands or default_allowed
        if command_name not in allowed:
            self.logger.warning("Command not in whitelist: %s", command_name)
            return False
        return True

    def _apply_security_level_config(self, container_config: Dict[str, Any], config: SandboxConfig) -> None:
        """
        Apply security level specific settings to container configuration.

        Extracted from _prepare_container_config() to reduce function length. Issue #620.

        Args:
            container_config: Container configuration dictionary to modify
            config: Sandbox configuration with security level
        """
        if config.security_level == SandboxSecurityLevel.HIGH:
            container_config["environment"]["SECURITY_LEVEL"] = "high"
            container_config["environment"]["MONITOR_ENABLED"] = "true"
        elif config.security_level == SandboxSecurityLevel.MEDIUM:
            container_config["environment"]["SECURITY_LEVEL"] = "medium"
            container_config["cap_add"] = ["DAC_OVERRIDE", "CHOWN"]
        else:  # LOW
            container_config["environment"]["SECURITY_LEVEL"] = "low"
            container_config["cap_add"] = [
                "DAC_OVERRIDE",
                "CHOWN",
                "FOWNER",
                "SETUID",
                "SETGID",
            ]

    def _apply_volume_config(self, container_config: Dict[str, Any], config: SandboxConfig) -> None:
        """
        Apply volume configuration to container.

        Extracted from _prepare_container_config() to reduce function length. Issue #620.

        Args:
            container_config: Container configuration dictionary to modify
            config: Sandbox configuration with volumes
        """
        if config.volumes:
            container_config["volumes"] = config.volumes
        else:
            # Default volumes
            container_config["tmpfs"] = {  # nosec B108  # container tmpfs mounts
                "/tmp": "size=50M,mode=1777",
                "/sandbox/tmp": "size=50M,mode=1777",
            }

    def _prepare_container_config(self, command: str | List[str], config: SandboxConfig) -> Dict[str, Any]:
        """Prepare Docker container configuration"""
        container_config = {
            "image": "autobot/secure-sandbox:latest",
            "command": command if isinstance(command, list) else command.split(),
            "name": f"{self.container_prefix}{uuid.uuid4().hex[:8]}",
            "detach": True,
            "remove": False,
            **hardening_kwargs(
                network_mode="none" if not config.enable_network else "bridge",
                read_only=True,
                memory_limit=config.memory_limit,
                cpu_quota=int(config.cpu_limit * CPU_PERIOD_US),
            ),
            "environment": config.environment or {},
            "labels": {
                "com.autobot.sandbox": "true",
                "com.autobot.security": config.security_level.value,
                "com.autobot.timestamp": str(time.time()),
            },
        }

        self._apply_security_level_config(container_config, config)
        self._apply_volume_config(container_config, config)

        return container_config

    def _parse_logs(self, stdout_raw: bytes, stderr_raw: bytes = b"") -> Tuple[str, str]:
        """Decode per-stream container log bytes into (stdout, stderr) text (GH#11629).

        Callers must fetch each stream separately (``container.logs(stdout=...,
        stderr=...)``): docker-py already strips Docker's 8-byte stream-frame
        headers from non-tty non-streaming logs and merges the payloads, so a
        combined fetch is impossible to demux at this layer.
        """
        try:
            return self._decode_log_stream(stdout_raw), self._decode_log_stream(stderr_raw)
        except Exception:
            return "", "Failed to parse logs"

    @staticmethod
    def _decode_log_stream(raw: bytes) -> str:
        """Decode and normalize a single container log stream."""
        return _strip_ansi(_dedup_consecutive(raw.decode("utf-8", errors="replace")))

    def _parse_resource_usage(self, stats: Dict[str, Any]) -> Dict[str, Any]:
        """Parse container stats into resource usage metrics"""
        try:
            cpu_stats = stats.get("cpu_stats", {})
            memory_stats = stats.get("memory_stats", {})

            # Calculate CPU usage percentage
            cpu_delta = cpu_stats.get("cpu_usage", {}).get("total_usage", 0) - stats.get("precpu_stats", {}).get(
                "cpu_usage", {}
            ).get("total_usage", 0)
            system_delta = cpu_stats.get("system_cpu_usage", 0) - stats.get("precpu_stats", {}).get(
                "system_cpu_usage", 0
            )

            cpu_percent = 0.0
            if system_delta > 0:
                cpu_percent = (cpu_delta / system_delta) * 100.0

            return {
                "cpu_percent": cpu_percent,
                "memory_used": memory_stats.get("usage", 0),
                "memory_limit": memory_stats.get("limit", 0),
                "memory_percent": ((memory_stats.get("usage", 0) / memory_stats.get("limit", 1)) * 100),
            }
        except Exception as e:
            self.logger.error("Failed to parse resource usage: %s", e)
            return {}

    async def _monitor_container(self, container_id: str, sandbox_id: str):
        """Monitor container for security events"""
        try:
            container = self.docker_client.containers.get(container_id)

            # Stream logs for security events
            for line in container.logs(stream=True, follow=True):
                try:
                    log_line = line.decode("utf-8", errors="replace")

                    # Check for security indicators
                    security_indicators = [
                        ("BLOCKED_OUT:", "network_blocked"),
                        ("BLOCKED_IN:", "network_blocked"),
                        ("PORT_SCAN:", "port_scan_detected"),
                        ("ANOMALY DETECTED:", "anomaly_detected"),
                        ("EMERGENCY:", "emergency_action"),
                    ]

                    for indicator, event_type in security_indicators:
                        if indicator in log_line:
                            event = {
                                "timestamp": time.time(),
                                "type": event_type,
                                "message": log_line.strip(),
                                "container_id": sandbox_id,
                            }

                            # Store in Redis (Issue #361 - avoid blocking)
                            event_key = f"{self.security_events_key}{sandbox_id}"
                            event_json = json.dumps(event)
                            await asyncio.to_thread(
                                lambda: (
                                    self.redis_client.lpush(event_key, event_json),
                                    self.redis_client.expire(event_key, TTL_1_HOUR),
                                )
                            )

                            self.logger.warning(f"Security event in {sandbox_id}: {event_type}")

                except Exception as e:
                    self.logger.error("Error processing container log: %s", e)

        except Exception as e:
            self.logger.error("Container monitoring error: %s", e)

    async def _collect_security_events(self, container_id: str) -> List[Dict[str, Any]]:
        """Collect security events for a container"""
        try:
            event_key = f"{self.security_events_key}{container_id}"
            events = []

            # Get all events from Redis (Issue #361 - avoid blocking)
            raw_events = await asyncio.to_thread(self.redis_client.lrange, event_key, 0, -1)

            for raw_event in raw_events:
                try:
                    event = json.loads(raw_event)
                    events.append(event)
                except Exception as e:
                    self.logger.debug("Skipping malformed security event: %s", e)

            return events

        except Exception as e:
            self.logger.error("Failed to collect security events: %s", e)
            return []

    async def _log_execution_metrics(self, container_id: str, result: SandboxResult):
        """Log execution metrics to Redis"""
        try:
            metrics = {
                "container_id": container_id,
                "timestamp": time.time(),
                "success": result.success,
                "exit_code": result.exit_code,
                "execution_time": result.execution_time,
                "resource_usage": result.resource_usage,
                "security_events_count": len(result.security_events),
            }

            # Store in Redis (Issue #361 - avoid blocking)
            metrics_key = f"{self.metrics_key}{container_id}"
            metrics_json = json.dumps(metrics)
            success = result.success

            def _store_metrics():
                self.redis_client.setex(metrics_key, TTL_1_HOUR, metrics_json)
                stat_key = "successful_executions" if success else "failed_executions"
                self.redis_client.hincrby("autobot:sandbox:stats", stat_key, 1)

            await asyncio.to_thread(_store_metrics)

        except Exception as e:
            self.logger.error("Failed to log metrics: %s", e)

    async def _cleanup_container(self, container_id: str):
        """Clean up container and related resources"""
        try:
            # Remove from active containers
            docker_id = self.active_containers.pop(container_id, None)

            if docker_id:
                try:
                    container = self.docker_client.containers.get(docker_id)
                    container.remove(force=True)
                    self.logger.info("Cleaned up container %s", container_id)
                except Exception as e:
                    self.logger.error("Failed to remove container: %s", e)

            # Clean up Redis keys (they have TTL but we can be explicit)
            # Keys will expire automatically

        except Exception as e:
            self.logger.error("Cleanup error: %s", e)

    async def get_sandbox_stats(self) -> Dict[str, Any]:
        """Get sandbox execution statistics"""
        try:
            # Issue #361 - avoid blocking
            stats = await asyncio.to_thread(self.redis_client.hgetall, "autobot:sandbox:stats")

            # hincrby at _log_metrics writes str field names and the shared client
            # is decode_responses=True, so hgetall yields str keys. Probing with
            # bytes literals always missed and both counters read 0 (#13274).
            return {
                "successful_executions": int(decode_redis_value(stats.get("successful_executions")) or 0),
                "failed_executions": int(decode_redis_value(stats.get("failed_executions")) or 0),
                "active_containers": len(self.active_containers),
                "security_levels_available": [level.value for level in SandboxSecurityLevel],
            }

        except Exception as e:
            self.logger.error("Failed to get stats: %s", e)
            return {}


# Global instance for easy access with lazy initialization
# Lazy loading prevents startup blocking while ensuring security is available


def _create_secure_sandbox() -> SecureSandboxExecutor | None:
    """Factory for the global SecureSandboxExecutor singleton.

    Returns None on Docker initialisation failure so callers can degrade
    gracefully.  The None result is cached by lazy_optional_singleton so
    construction is only attempted once (Issue #5576).
    """
    try:
        logger.info("Initializing secure sandbox for command execution security")
        instance = SecureSandboxExecutor()
        logger.info("Secure sandbox initialized successfully")
        return instance
    except Exception as e:
        logger.error("Failed to initialize secure sandbox: %s", e)
        logger.warning("Command execution will proceed without sandboxing - SECURITY RISK")
        return None


get_secure_sandbox = lazy_optional_singleton(_create_secure_sandbox)


# Maintain backward compatibility
secure_sandbox = None  # Will be initialized on first access via get_secure_sandbox()


async def execute_in_sandbox(
    command: str | List[str],
    security_level: str = "high",
    timeout: int = int(_ssot_config.timeout.sandbox),
    **kwargs,
) -> SandboxResult:
    """
    Convenience function to execute a command in the sandbox.

    Args:
        command: Command to execute
        security_level: Security level (low, medium, high)
        timeout: Execution timeout in seconds
        **kwargs: Additional configuration options

    Returns:
        SandboxResult with execution details
    """
    sandbox = get_secure_sandbox()
    if sandbox is None:
        # Fallback error result when sandbox unavailable
        return SandboxResult(
            success=False,
            exit_code=-1,
            stdout="",
            stderr="Secure sandbox unavailable - command execution blocked for security",
            execution_time=0,
            container_id="unavailable",
            security_events=[
                {
                    "type": "sandbox_unavailable",
                    "command": str(command),
                    "reason": "Failed to initialize secure sandbox",
                    "timestamp": time.time(),
                }
            ],
            resource_usage={},
            metadata={"error": "sandbox_unavailable"},
        )

    config = SandboxConfig(security_level=SandboxSecurityLevel(security_level), timeout=timeout, **kwargs)

    return await sandbox.execute_command(command, config)
