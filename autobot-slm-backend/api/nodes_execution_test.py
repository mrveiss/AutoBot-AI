# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for Node Remote Execution API security (#3421).

Security model being tested:
- _validate_command() tokenises with shlex.split() and checks the first token
  (executable name) against ALLOWED_EXECUTABLES.
- _run_command() passes the split tokens as argv, with no shell.
- _run_via_ssh() sends them as one shlex.join() string, because the node's login
  shell reads what ssh sends (#23785).  A standalone operator ("ls ; bash") is
  refused; a glued one ("ls /tmp; bash") is text in an argument of ls.
- Commands whose first token is not in the allowlist are rejected at HTTP 400.
- Unmatched quotes cause shlex.ValueError → HTTP 400.

Covers:
- Permitted executables pass validation.
- Executables not in the allowlist are rejected.
- Unmatched-quote parse errors are rejected.
- Empty / whitespace-only commands are rejected.
- Absolute-path prefixes (e.g. /bin/bash) are stripped for the allowlist check.
- Audit logging records command and acting user.
- SSH uses known_hosts (StrictHostKeyChecking=yes or accept-new), never =no.
"""

import asyncio
import importlib.util
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

# ---------------------------------------------------------------------------
# Path setup — allow importing without full app initialisation
# ---------------------------------------------------------------------------

_backend_root = Path(__file__).parent.parent
sys.path.insert(0, str(_backend_root))

# Stub heavy dependencies before importing the module under test.
_models_stub = MagicMock()
_models_stub.EventSeverity = MagicMock()
_models_stub.NodeEventType = MagicMock()
_models_stub.Node = MagicMock()
_models_stub.NodeEvent = MagicMock()
_models_stub.NodeStatus = MagicMock()
sys.modules.setdefault("models.database", _models_stub)
sys.modules.setdefault("services.auth", MagicMock())
sys.modules.setdefault("services.database", MagicMock())
sys.modules.setdefault("sqlalchemy", MagicMock())
sys.modules.setdefault("sqlalchemy.ext.asyncio", MagicMock())

_spec = importlib.util.spec_from_file_location("nodes_execution", Path(__file__).parent / "nodes_execution.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

_validate_command = _mod._validate_command
_check_sensitive_path = _mod._check_sensitive_path
ALLOWED_EXECUTABLES = _mod.ALLOWED_EXECUTABLES
_FILE_READ_EXECUTABLES = _mod._FILE_READ_EXECUTABLES
_is_local_ip = _mod._is_local_ip
_run_command = _mod._run_command
_run_via_ssh = _mod._run_via_ssh
_SSH_SYSTEM_KNOWN_HOSTS_PATH = _mod._SSH_SYSTEM_KNOWN_HOSTS_PATH
_audit_execute_event = _mod._audit_execute_event
NodeExecuteRequest = _mod.NodeExecuteRequest


class TestShellMetacharactersAreInertWithShellFalse:
    """
    An operator glued to a word (/tmp;) or a newline is NOT rejected by
    _validate_command: shlex.split() treats it as part of the arguments.  A
    standalone operator is refused (nodes_execution_ssh_test.py).

    Locally _run_command gives the tokens to execve(), so ; is a literal
    argument.  Over SSH the node's shell reads the command, and it is inert only
    because _run_via_ssh quotes every token (#23785).  These cases cover what
    validation accepts; the argv given to ssh is pinned in
    nodes_execution_ssh_test.py.
    """

    @pytest.mark.parametrize(
        "cmd, expected_first_token",
        [
            # shlex keeps ';' attached to the preceding argument
            ("ls /tmp; rm -rf /", "ls"),
            # shlex splits on spaces but ; is treated as part of /tmp;
            ("cat /var/log/autobot.log /tmp/a;b", "cat"),
        ],
    )
    def test_metachar_cmds_pass_validation_but_shell_is_false(self, cmd, expected_first_token):
        """_validate_command returns the executable; the rest are its arguments."""
        executable = _validate_command(cmd)
        assert executable == expected_first_token

        # The second command's words are arguments of the first.
        import shlex as _shlex

        tokens = _shlex.split(cmd)
        assert tokens[0] == expected_first_token


# ---------------------------------------------------------------------------
# _check_sensitive_path — path denylist for cat/head/tail (#3475)
# ---------------------------------------------------------------------------


class TestCheckSensitivePath:
    """cat/head/tail must not be allowed to read sensitive file paths."""

    # --- sensitive paths that must be blocked ---

    @pytest.mark.parametrize(
        "cmd",
        [
            # /etc/ prefix — credentials, shadow, sudoers, ssh server keys, etc.
            "cat /etc/passwd",
            "cat /etc/shadow",
            "cat /etc/sudoers",
            "head /etc/os-release",
            "tail /etc/hosts",
            "cat /etc/ssh/sshd_config",
            # /root/ — root home directory
            "cat /root/.bashrc",
            "head /root/secret.txt",
            # /home/ — user home dirs contain .ssh, .env, credentials
            "cat /home/autobot/.bashrc",
            "tail /home/ubuntu/.ssh/authorized_keys",
            # /proc/ and /sys/ — kernel/process info leaks
            "cat /proc/1/environ",
            "head /sys/kernel/security/lsm",
            # /var/lib/ — databases, docker volumes, etc.
            "cat /var/lib/docker/volumes/mydata/_data/db.sqlite",
            # Sensitive filename patterns — any directory
            "cat /opt/autobot/config.env",
            "head /tmp/deploy.key",
            "tail /srv/certs/server.pem",
            "cat /tmp/id_rsa",
            "head /tmp/authorized_keys",
            "cat /opt/app/.htpasswd",
            "tail /home/user/.netrc",
            # Path traversal attempts normalised to sensitive prefix
            "cat /opt/../etc/passwd",
            "head /var/log/../../etc/shadow",
        ],
    )
    def test_sensitive_paths_rejected(self, cmd):
        """cat/head/tail targeting sensitive paths/filenames are rejected with HTTP 400."""
        with pytest.raises(HTTPException) as exc_info:
            _validate_command(cmd)
        assert exc_info.value.status_code == 400
        assert "restricted" in exc_info.value.detail

    # --- safe paths that must be allowed ---

    @pytest.mark.parametrize(
        "cmd",
        [
            # AutoBot log files — primary legitimate use
            "cat /var/log/autobot.log",
            "head /var/log/autobot-backend.log",
            "tail /var/log/syslog",
            "tail -n 100 /var/log/nginx/access.log",
            # /tmp — transient scratch files
            "cat /tmp/autobot_output.txt",
            "head /tmp/result.json",
            # /opt/autobot — autobot application files (non-secret)
            "cat /opt/autobot/version.txt",
            # Flags only — no path argument
            "head -n 10",
        ],
    )
    def test_safe_paths_allowed(self, cmd):
        """cat/head/tail targeting safe paths are not rejected by path check."""
        # Should not raise for the path check (may still raise for other reasons
        # but the important thing is _check_sensitive_path does not block these)
        executable = _validate_command(cmd)
        assert executable in _FILE_READ_EXECUTABLES

    # --- non-file-read executables are unaffected ---

    def test_non_file_read_executables_skip_path_check(self):
        """ls, df, ps etc. bypass _check_sensitive_path entirely."""
        # ls /etc is fine — it only lists, doesn't read content
        executable = _validate_command("ls /etc")
        assert executable == "ls"

    def test_path_traversal_into_etc_blocked(self):
        """Path traversal via ../ that resolves to /etc is blocked."""
        with pytest.raises(HTTPException) as exc_info:
            _validate_command("cat /var/log/../../etc/shadow")
        assert exc_info.value.status_code == 400
        assert "restricted" in exc_info.value.detail

    def test_bare_etc_directory_blocked(self):
        """cat /etc (without trailing slash) is blocked."""
        with pytest.raises(HTTPException) as exc_info:
            _validate_command("cat /etc")
        assert exc_info.value.status_code == 400

    def test_relative_path_rejected(self):
        """Relative paths bypass the prefix denylist and are always rejected."""
        with pytest.raises(HTTPException) as exc_info:
            _validate_command("cat etc/passwd")
        assert exc_info.value.status_code == 400
        assert "absolute" in exc_info.value.detail

    def test_relative_dotdot_rejected(self):
        """Relative ../traversal paths are rejected before normalisation."""
        with pytest.raises(HTTPException) as exc_info:
            _validate_command("cat ../../etc/shadow")
        assert exc_info.value.status_code == 400
        assert "absolute" in exc_info.value.detail

    def test_env_file_in_any_directory_blocked(self):
        """A .env file under any directory is blocked by filename rule."""
        with pytest.raises(HTTPException) as exc_info:
            _validate_command("cat /opt/myapp/.env")
        assert exc_info.value.status_code == 400
        assert "restricted" in exc_info.value.detail

    def test_key_file_in_tmp_blocked(self):
        """A .key file even under /tmp is blocked by filename rule."""
        with pytest.raises(HTTPException) as exc_info:
            _validate_command("head /tmp/server.key")
        assert exc_info.value.status_code == 400


# ---------------------------------------------------------------------------
# NodeExecuteRequest schema validation
# ---------------------------------------------------------------------------


class TestNodeExecuteRequestSchema:
    def test_max_length_enforced(self):
        """Command longer than 4096 chars is rejected by the schema."""
        with pytest.raises(Exception):
            NodeExecuteRequest(command="x" * 4097)

    def test_min_length_enforced(self):
        """Empty command is rejected by the schema."""
        with pytest.raises(Exception):
            NodeExecuteRequest(command="")

    def test_valid_command_accepted(self):
        """A valid command within length limits is accepted."""
        req = NodeExecuteRequest(command="systemctl status nginx")
        assert req.command == "systemctl status nginx"

    def test_default_timeout(self):
        """Default timeout is 300 seconds."""
        req = NodeExecuteRequest(command="df -h")
        assert req.timeout == 300


# ---------------------------------------------------------------------------
# _is_local_ip
# ---------------------------------------------------------------------------


class TestIsLocalIp:
    def test_loopback_is_local(self):
        assert _is_local_ip("127.0.0.1") is True
        assert _is_local_ip("::1") is True
        assert _is_local_ip("localhost") is True

    def test_remote_is_not_local(self):
        assert _is_local_ip("10.0.0.99") is False
        assert _is_local_ip("192.168.1.1") is False


# ---------------------------------------------------------------------------
# _run_via_ssh — known_hosts flag (StrictHostKeyChecking=no must not appear)
# ---------------------------------------------------------------------------


def _stream(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


class TestRunViaSshKnownHosts:
    """Verify SSH is called with known_hosts checking, not StrictHostKeyChecking=no."""

    @pytest.mark.asyncio
    async def test_uses_strict_host_key_checking_when_known_hosts_exists(self, tmp_path):
        """When known_hosts file exists, StrictHostKeyChecking=yes is passed."""
        known_hosts = tmp_path / "known_hosts"
        await asyncio.to_thread(known_hosts.write_text, "10.0.0.1 ssh-rsa AAAA...", encoding="utf-8")

        captured_cmd: list[str] = []

        async def fake_exec(*args, **kwargs):
            captured_cmd.extend(args)
            proc = MagicMock()
            proc.stdout, proc.stderr, proc.wait = _stream(b"ok"), _stream(b""), AsyncMock(return_value=0)
            proc.returncode = 0
            proc.kill = MagicMock()
            return proc

        with (
            patch.object(_mod, "_SSH_KNOWN_HOSTS_PATH", str(known_hosts)),
            patch.object(_mod, "_SSH_KEY_PATH", "/nonexistent/key"),
            patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
        ):
            await _run_via_ssh("10.0.0.1", "autobot", 22, ["systemctl", "status", "nginx"], 10)

        ssh_opts = " ".join(captured_cmd)
        assert "StrictHostKeyChecking=yes" in ssh_opts, f"Expected StrictHostKeyChecking=yes in: {ssh_opts}"
        assert "StrictHostKeyChecking=no" not in ssh_opts

    @pytest.mark.asyncio
    async def test_falls_back_to_system_known_hosts_when_user_file_absent(self, tmp_path):
        """Falls back to system known_hosts when per-user file is absent (#3469)."""
        missing_user_path = str(tmp_path / "nonexistent_known_hosts")
        system_known_hosts = tmp_path / "ssh_known_hosts"
        await asyncio.to_thread(system_known_hosts.write_text, "10.0.0.2 ssh-rsa AAAA...", encoding="utf-8")

        captured_cmd: list[str] = []

        async def fake_exec(*args, **kwargs):
            captured_cmd.extend(args)
            proc = MagicMock()
            proc.stdout, proc.stderr, proc.wait = _stream(b"ok"), _stream(b""), AsyncMock(return_value=0)
            proc.returncode = 0
            proc.kill = MagicMock()
            return proc

        with (
            patch.object(_mod, "_SSH_KNOWN_HOSTS_PATH", missing_user_path),
            patch.object(_mod, "_SSH_SYSTEM_KNOWN_HOSTS_PATH", str(system_known_hosts)),
            patch.object(_mod, "_SSH_KEY_PATH", "/nonexistent/key"),
            patch("asyncio.create_subprocess_exec", side_effect=fake_exec),
        ):
            await _run_via_ssh("10.0.0.2", "autobot", 22, ["df", "-h"], 10)

        ssh_opts = " ".join(captured_cmd)
        assert "StrictHostKeyChecking=yes" in ssh_opts, f"Expected strict checking: {ssh_opts}"
        assert str(system_known_hosts) in ssh_opts, f"Expected system known_hosts: {ssh_opts}"
        assert "/dev/null" not in ssh_opts, "Must not use /dev/null as known_hosts"
        assert "accept-new" not in ssh_opts, "Must not use accept-new when file exists"

    @pytest.mark.asyncio
    async def test_refuses_connection_when_no_known_hosts_files_exist(self, tmp_path):
        """Raises HTTP 503 when neither per-user nor system known_hosts file exists (#3469)."""
        missing_user_path = str(tmp_path / "nonexistent_user_known_hosts")
        missing_system_path = str(tmp_path / "nonexistent_system_known_hosts")

        with (
            patch.object(_mod, "_SSH_KNOWN_HOSTS_PATH", missing_user_path),
            patch.object(_mod, "_SSH_SYSTEM_KNOWN_HOSTS_PATH", missing_system_path),
            patch.object(_mod, "_SSH_KEY_PATH", "/nonexistent/key"),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await _run_via_ssh("10.0.0.2", "autobot", 22, ["df", "-h"], 10)

        assert exc_info.value.status_code == 503
        assert "known_hosts" in exc_info.value.detail
        assert "Ansible" in exc_info.value.detail


# ---------------------------------------------------------------------------
# _audit_execute_event — records command and user identity
# ---------------------------------------------------------------------------


class TestAuditExecuteEvent:
    """Audit event must include command and acting_user in details."""

    @pytest.mark.asyncio
    async def test_audit_event_includes_command_and_user(self):
        """details dict contains 'command' and 'acting_user' keys."""
        recorded_events: list = []

        mock_db = AsyncMock()
        mock_db.add = lambda e: recorded_events.append(e)
        mock_db.commit = AsyncMock()

        class FakeNodeEvent:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

        with patch.object(_mod, "NodeEvent", FakeNodeEvent):
            await _audit_execute_event(
                db=mock_db,
                node_id="node-1",
                job_id="job-abc",
                command="systemctl status nginx",
                acting_user="alice",
                exit_code=0,
                duration_ms=42,
                severity=_mod.EventSeverity.INFO,
            )

        assert len(recorded_events) == 1
        event = recorded_events[0]
        assert event.details["command"] == "systemctl status nginx"
        assert event.details["acting_user"] == "alice"
        assert event.details["exit_code"] == 0
        assert event.details["job_id"] == "job-abc"
        assert "alice" in event.message
        assert "job-abc" in event.message

    @pytest.mark.asyncio
    async def test_audit_event_truncates_long_command_in_message(self):
        """Long commands are truncated in the message but stored in full in details."""
        recorded_events: list = []

        mock_db = AsyncMock()
        mock_db.add = lambda e: recorded_events.append(e)
        mock_db.commit = AsyncMock()

        class FakeNodeEvent:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

        long_cmd = "df " + "-h " * 60  # > 120 chars
        with patch.object(_mod, "NodeEvent", FakeNodeEvent):
            await _audit_execute_event(
                db=mock_db,
                node_id="node-1",
                job_id="job-xyz",
                command=long_cmd,
                acting_user="bob",
                exit_code=1,
                duration_ms=100,
                severity=_mod.EventSeverity.WARNING,
            )

        event = recorded_events[0]
        # Full command preserved in details
        assert event.details["command"] == long_cmd
        # Message contains truncation marker
        assert "..." in event.message
