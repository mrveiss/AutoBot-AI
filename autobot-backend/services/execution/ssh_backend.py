# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SSH Execution Backend (Issue #4343)

Executes tasks on remote machines via SSH.
Supports key-based and password authentication.
"""

import asyncio
import shlex
import threading
from typing import Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_ssh import DEFAULT_SSH_PORT
from autobot_shared.time_utils import now_utc

try:
    import paramiko
    from paramiko import RejectPolicy, SSHClient
except ImportError:
    paramiko = None
    SSHClient = None

from services.execution.base_backend import (
    BackendType,
    ExecutionBackend,
    ExecutionResult,
    ExecutionStatus,
    ExecutionTask,
)

logger = get_logger(__name__)


class _RemoteCommand:
    """One command on its own channel. ``run`` blocks; ``close`` may be called from another thread."""

    def __init__(self) -> None:
        self._channel = None
        self._closed = False
        self._lock = threading.Lock()

    def run(self, client: "SSHClient", cmd: str, open_timeout: int) -> Tuple[str, str, int]:
        """Send *cmd* and read its output and exit status."""
        channel = client.get_transport().open_session(timeout=open_timeout)
        with self._lock:
            self._channel = channel
            if self._closed:  # given up on while the channel was opening
                channel.close()
                raise RuntimeError("SSH command abandoned before it was sent")
        channel.exec_command(cmd)  # nosec B601  # callers quote the code with shlex.quote
        stdout = channel.makefile("rb").read().decode(encoding="utf-8", errors="replace")
        stderr = channel.makefile_stderr("rb").read().decode(encoding="utf-8", errors="replace")
        return stdout, stderr, channel.recv_exit_status()

    def close(self) -> None:
        """Close the channel, which also ends a read or exit-status wait in ``run``."""
        with self._lock:
            self._closed = True
            if self._channel is not None:
                self._channel.close()


def _close_abandoned(connecting: asyncio.Future) -> None:
    """Close a connection nobody is waiting for any more."""
    if connecting.cancelled():
        return
    error = connecting.exception()
    if error is not None:
        logger.warning("Abandoned SSH connect failed: %s", describe_failure(error))
        return
    connecting.result().close()


class SSHBackend(ExecutionBackend):
    """Execute tasks on remote machines via SSH (Issue #4343)."""

    def __init__(
        self,
        hostname: str,
        port: int = DEFAULT_SSH_PORT,
        username: str = "autobot",
        password: str | None = None,
        private_key_path: str | None = None,
        timeout: int = 30,
    ) -> None:
        """Initialize SSH backend.

        Args:
            hostname: Remote host address
            port: SSH port (default: 22)
            username: SSH username
            password: SSH password (if using password auth)
            private_key_path: Path to private key (if using key auth)
            timeout: Connection timeout in seconds

        Raises:
            RuntimeError: If paramiko is not installed
        """
        super().__init__(BackendType.SSH)

        if paramiko is None:
            raise RuntimeError("paramiko package not installed. " "Install with: pip install paramiko")

        self.hostname = hostname
        self.port = port
        self.username = username
        self.password = password
        self.private_key_path = private_key_path
        self.timeout = timeout
        self._client: SSHClient | None = None
        self._connect_lock = asyncio.Lock()

    async def execute(self, task: ExecutionTask) -> ExecutionResult:
        """Execute task on remote machine via SSH.

        Args:
            task: ExecutionTask with code

        Returns:
            ExecutionResult with captured output

        Raises:
            RuntimeError: If SSH connection fails
        """
        if not await self.is_healthy():
            raise RuntimeError("SSH backend is not healthy")

        result = ExecutionResult(
            task_id=task.task_id,
            status=ExecutionStatus.PENDING,
            backend_type=self.backend_type.value,
        )

        try:
            result.started_at = now_utc()
            result.status = ExecutionStatus.RUNNING

            # Get SSH client
            client = await self._get_ssh_client()

            # Prepare command
            cmd = self._prepare_command(task)

            # Execute with timeout
            try:
                output = await self._run_remote(client, cmd, task.timeout_seconds)
                result.stdout, result.stderr, result.return_code = output

                result.status = ExecutionStatus.SUCCESS if result.return_code == 0 else ExecutionStatus.FAILED

            except asyncio.TimeoutError:
                result.status = ExecutionStatus.TIMEOUT
                result.stderr = f"Command exceeded timeout of {task.timeout_seconds}s"
                result.return_code = -1

        except Exception as e:
            result.status = ExecutionStatus.FAILED
            result.stderr = f"SSH execution error: {str(e)}"
            result.return_code = -1
            logger.exception(f"Error executing task {task.task_id} via SSH: {e}")

        finally:
            result.completed_at = now_utc()
            if result.started_at:
                result.execution_time_ms = (result.completed_at - result.started_at).total_seconds() * 1000

        return result

    async def health_check(self) -> bool:
        """Check if SSH connection is available.

        Returns:
            True if SSH connection can be established
        """
        try:
            client = await self._get_ssh_client()
            # Try a simple command
            # Hardcoded literal command in health check, not user input.
            await self._run_remote(client, "true", self.timeout)
            return True
        except Exception as e:
            logger.warning(f"SSH health check failed: {e}")
            return False

    async def cleanup(self) -> None:
        """Close SSH connection."""
        if self._client:
            try:
                self._client.close()
            except Exception as e:
                logger.warning(f"Error closing SSH connection: {e}")

    async def verify_task_compatibility(self, task: ExecutionTask) -> Tuple[bool, str]:
        """Verify task can run via SSH.

        Args:
            task: Task to check

        Returns:
            Tuple of (is_compatible, reason)
        """
        supported_languages = ["python", "bash", "shell"]
        if task.language.lower() not in supported_languages:
            return (
                False,
                f"Language '{task.language}' not supported via SSH. " f"Supported: {', '.join(supported_languages)}",
            )

        return True, ""

    async def _get_ssh_client(self) -> SSHClient:
        """Get or create SSH client connection.

        Returns:
            Connected SSHClient instance

        Raises:
            RuntimeError: If connection fails
        """
        async with self._connect_lock:  # connecting yields now: one connection, not one per waiter
            if self._client is None:
                connecting = asyncio.ensure_future(asyncio.to_thread(self._connect))
                try:
                    self._client = await asyncio.shield(connecting)
                except asyncio.CancelledError:
                    # The thread cannot be stopped: close what it opens once it is done.
                    connecting.add_done_callback(_close_abandoned)
                    raise
        return self._client

    def _connect(self) -> SSHClient:
        """Open a new connection. Blocks; run it in a thread."""
        client = SSHClient()
        client.load_system_host_keys()
        client.set_missing_host_key_policy(RejectPolicy())

        try:
            client.connect(
                self.hostname,
                port=self.port,
                username=self.username,
                password=self.password,
                key_filename=self.private_key_path,
                timeout=self.timeout,
            )
        except Exception as e:
            err_msg = str(e)
            if "not found in known_hosts" in err_msg or ("Server" in err_msg and "known_hosts" in err_msg):
                raise RuntimeError(
                    f"SSH host key for '{self.hostname}' is not in known_hosts. "
                    "Run: ssh-keyscan -H <host> >> ~/.ssh/known_hosts as the autobot service user."
                ) from e
            raise RuntimeError(f"SSH connection failed: {e}") from e
        return client

    async def _run_remote(self, client: SSHClient, cmd: str, limit: float | None) -> Tuple[str, str, int]:
        """Run *cmd* in a thread for at most *limit* seconds.

        The channel is closed on success, time limit and cancellation alike. Without a
        pseudo-terminal the server does not signal the remote process on close.
        """
        command = _RemoteCommand()
        try:
            return await asyncio.wait_for(asyncio.to_thread(command.run, client, cmd, self.timeout), limit)
        finally:
            command.close()

    def _prepare_command(self, task: ExecutionTask) -> str:
        """Prepare command for SSH execution.

        Args:
            task: ExecutionTask with code

        Returns:
            Command string for SSH
        """
        interpreter = "python" if task.language.lower() == "python" else "bash"
        return f"{interpreter} -c {shlex.quote(task.code)}"  # the code arrives byte for byte
