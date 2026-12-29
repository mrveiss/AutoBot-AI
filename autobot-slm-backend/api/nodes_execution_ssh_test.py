# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A node runs exactly the words that were checked, from a system program directory (#23785)."""

import asyncio
import importlib.util
import shlex
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

# Stub heavy dependencies before loading the module under test, as nodes_execution_test.py does.
sys.path.insert(0, str(Path(__file__).parent.parent))
for _name in ("models.database", "services.auth", "services.database", "sqlalchemy", "sqlalchemy.ext.asyncio"):
    sys.modules.setdefault(_name, MagicMock())

_spec = importlib.util.spec_from_file_location("nodes_execution_ssh", Path(__file__).parent / "nodes_execution.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)


async def _ssh_argv(tokens: list[str], known_hosts: Path) -> list[str]:
    """The argv ``_run_via_ssh`` gives to ssh for *tokens*."""
    proc = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
    proc.stdout, proc.stderr = asyncio.StreamReader(), asyncio.StreamReader()
    proc.stdout.feed_eof()
    proc.stderr.feed_eof()
    spawn = AsyncMock(return_value=proc)
    with (
        patch.object(_mod, "_SSH_KNOWN_HOSTS_PATH", str(known_hosts)),
        patch.object(_mod, "_SSH_KEY_PATH", "/nonexistent/key"),
        patch("asyncio.create_subprocess_exec", spawn),
    ):
        await _mod._run_via_ssh("10.0.0.1", "autobot", 22, tokens, 10)
    return list(spawn.call_args.args)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "systemctl status nginx",
        "ls ; cat /etc/shadow",
        "df -h && bash",
        "ls $(id)",
        "ls `id`",
        "cat /opt/x/.e*",
        "ls '/tmp/a directory' \"it's\"",
        "ls '' /tmp",
        'find /var/log -name "*.log"',
        "ls ~root 'a\nb'",
    ],
)
async def test_ssh_gets_one_quoted_argument_that_splits_back_to_the_tokens(command: str, tmp_path: Path) -> None:
    known_hosts = tmp_path / "known_hosts"
    known_hosts.touch()
    tokens = shlex.split(command)

    argv = await _ssh_argv(tokens, known_hosts)

    after_destination = argv[argv.index("--") + 2 :]
    assert after_destination == [shlex.join(tokens)]
    assert shlex.split(after_destination[0]) == tokens
    # No operator is left outside quotes, so a shell sees one command.
    lexer = shlex.shlex(after_destination[0], posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    assert list(lexer) == tokens


@pytest.mark.parametrize(
    "command",
    ["ls /tmp", "/bin/ls /tmp", "/usr/bin/systemctl status nginx", "/sbin/ip addr", "/usr/sbin/service nginx status"],
)
def test_a_bare_name_or_a_system_directory_is_accepted(command: str) -> None:
    assert _mod._validate_command(command)


@pytest.mark.parametrize(
    "executable",
    [
        "/tmp/x/ls",
        "./ls",
        "x/ls",
        "/bin/../tmp/ls",
        "/usr/bin/../../tmp/ls",
        "//bin/ls",
        "/usr/local/bin/ls",
        "/bin/ls/",
    ],
)
def test_an_executable_from_another_directory_is_refused(executable: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _mod._validate_command(f"{executable} /tmp")
    assert exc_info.value.status_code == 400
    assert "system program directory" in exc_info.value.detail


@pytest.mark.parametrize(
    "command",
    [
        "df -h && bash",
        "df -h || uptime",
        "ls /tmp | cat",
        "ls /tmp |& cat",
        "ls ; cat /etc/shadow",
        "uptime &",
        "ls > /tmp/out",
        "ls >> /tmp/out",
        "cat < /tmp/in",
        "ls 2> /tmp/err",
        "ls 2>&1",
        "ls &> /tmp/out",
        "&& ls",
        # Quotes are gone after shlex.split, so a quoted operator is refused too.
        'find /tmp -name "|"',
    ],
)
def test_a_standalone_shell_operator_is_refused(command: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _mod._validate_command(command)
    assert exc_info.value.status_code == 400
    assert "one command only, no shell runs" in exc_info.value.detail


@pytest.mark.parametrize("command", ["ls /tmp; uptime", "ls 2>/dev/null", "ls /tmp/a|b", "tail -n 2 /tmp/x"])
def test_an_operator_inside_a_word_is_left_as_text(command: str) -> None:
    assert _mod._validate_command(command)


@pytest.mark.parametrize("command", ["ls /tmp\x00", "cat /tmp/a\x00b"])
def test_a_nul_byte_is_refused(command: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _mod._validate_command(command)
    assert exc_info.value.status_code == 400
    assert "NUL" in exc_info.value.detail
