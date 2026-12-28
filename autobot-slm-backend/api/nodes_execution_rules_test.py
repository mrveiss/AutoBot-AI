# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The node execute route runs read-only diagnostics, one rule per program (#23786)."""

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

# Stub heavy dependencies before loading the module under test, as nodes_execution_test.py does.
sys.path.insert(0, str(Path(__file__).parent.parent))
for _name in ("models.database", "services.auth", "services.database", "sqlalchemy", "sqlalchemy.ext.asyncio"):
    sys.modules.setdefault(_name, MagicMock())

_spec = importlib.util.spec_from_file_location("nodes_execution_rules", Path(__file__).parent / "nodes_execution.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

_validate_command = _mod._validate_command
check_program, NodeCommandRefused = _mod.check_program, _mod.NodeCommandRefused


@pytest.mark.parametrize(
    "command",
    [
        # Every command the docs, the example workflow and the how-to pages send.
        "df -h /",
        "uptime",
        "systemctl is-active autobot-agent",
        "systemctl is-active autobot-agent nginx redis-server",
        # One or more forms of each program that stays.
        "systemctl status nginx",
        "systemctl --failed",
        "systemctl list-units --type=service --no-pager",
        "journalctl -u autobot-backend --no-pager -n 50",
        "journalctl --since '2 hours ago' -p err",
        "journalctl --since -1h",
        "journalctl -S '-2 days' -u nginx",
        "du --threshold -1M /var",
        "service nginx status",
        "service --status-all",
        "ping -c 4 192.0.2.1",
        "ping -c 100 -i 0.2 -W 2 192.0.2.1",
        "journalctl -b -1",
        "journalctl -k -b -1",
        "journalctl -kb -1",
        "journalctl -b",
        "journalctl --boot -1 -p err",
        "journalctl --lines 100",
        "journalctl --lines=100",
        "journalctl --lines",
        "journalctl -n",
        "journalctl -n50",
        "journalctl -n all",
        "journalctl -xen",
        "journalctl -xen 50",
        "journalctl -xeu nginx",
        "lsof -nP -iTCP -sTCP:LISTEN",
        "lsof -s",
        "top -b -w 200 -n 1",
        "ps -p 1,2 -o pid,cmd",
        "ss -tlnp",
        "netstat -tulnp",
        "ip -br addr show",
        "ps aux",
        "ps -ef",
        "ps -eo pid,cmd",
        "top -b -n 1",
        "uptime -p",
        "free -m",
        "du -sh /var/log",
        "lsof -nP -i :8001",
        "ls -lah --color=auto /opt",
        "head -5 /tmp/result.json",
        "tail -100 /var/log/syslog",
        "stat /etc/hosts",
        "file /tmp/result.json",
        "dpkg --list",
        "dpkg -s nginx",
        "rpm -qa",
        "rpm -aq",
        "autobot-status",
        "autobot-health",
    ],
)
def test_a_diagnostic_is_accepted(command: str) -> None:
    assert _validate_command(command) in _mod.ALLOWED_EXECUTABLES


@pytest.mark.parametrize(
    "executable",
    ["curl", "wget", "git", "find", "apt", "yum", "dnf", "nmap", "htop"],
)
def test_an_open_ended_program_is_refused(executable: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _validate_command(f"{executable} --version")
    assert exc_info.value.status_code == 400
    assert "read-only diagnostics" in exc_info.value.detail


@pytest.mark.parametrize(
    "command",
    [
        "systemctl restart nginx",
        "systemctl -H other status",
        "systemctl cat nginx",
        "service nginx restart",
        "service ../../tmp/x status",
        "service --status-all nginx",
        "dpkg -i /tmp/x.deb",
        "dpkg --list -i /tmp/x.deb",
        "dpkg nginx",
        "rpm -i /tmp/x.rpm",
        "rpm -i x -q",
        "journalctl --since -1h --rotate",
        "journalctl --unit -1h",
        "journalctl --since --rotate",
        "rpm -qp /tmp/x.rpm",
        "rpm --eval x",
        "ip netns exec x sh",
        "ip link set eth0 down",
        "ss -K",
        "ss -D /tmp/out",
        "netstat -c",
        "ps auxe",
        "ps e",
        "ps -p 1 e",
        "ps -axe",
        "journalctl --vacuum-size=1M",
        "journalctl --file /tmp/x",
        "journalctl --rot",
        "journalctl -f",
        "du --files0-from=/tmp/list",
        "du -X /tmp/list /tmp",
        "file -f /tmp/list",
        "file -C",
        "file -z /tmp/x.gz",
        "tail -f /tmp/x",
        "tail --follow /tmp/x",
        "ping -f 192.0.2.1",
        "free -s 1",
        "lsof +D /",
        "autobot-status --fix",
    ],
)
def test_a_word_without_a_rule_is_refused(command: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _validate_command(command)
    assert exc_info.value.status_code == 400


@pytest.mark.parametrize("command", ["cat notes.txt", "head -n 5 server.log", "tail -n +5 result.json", "cat /dev/sda"])
def test_a_file_read_needs_an_absolute_path_outside_the_restricted_places(command: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        _validate_command(command)
    assert exc_info.value.status_code == 400


def test_every_allowed_program_has_a_rule() -> None:
    assert _mod.ALLOWED_EXECUTABLES == frozenset(_mod.PROGRAM_RULES)


@pytest.mark.asyncio
async def test_a_file_is_read_where_its_path_leads() -> None:
    run = AsyncMock(side_effect=[(0, "/srv/logs/real.log\n", ""), (0, "line\n", "")])
    with patch.object(_mod, "_run_on_node", run):
        result = await _mod._run_following_links(MagicMock(), ["tail", "-n", "5", "/tmp/link.log"], 10)
    assert result == (0, "line\n", "")
    assert run.await_args_list[0].args[1] == ["realpath", "-e", "--", "/tmp/link.log"]
    assert run.await_args_list[1].args[1] == ["tail", "-n", "5", "/srv/logs/real.log"]


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["/etc/shadow", "/home/user/notes.txt", "/srv/app/.env", "/dev/sda"])
async def test_a_link_to_a_restricted_file_is_not_read(target: str) -> None:
    run = AsyncMock(return_value=(0, f"{target}\n", ""))
    with patch.object(_mod, "_run_on_node", run), pytest.raises(HTTPException) as exc_info:
        await _mod._run_following_links(MagicMock(), ["cat", "/tmp/notes.txt"], 10)
    assert exc_info.value.status_code == 400
    assert run.await_count == 1


@pytest.mark.asyncio
async def test_a_path_that_does_not_resolve_is_reported_and_not_read() -> None:
    run = AsyncMock(return_value=(1, "", "realpath: /tmp/none: No such file or directory"))
    with patch.object(_mod, "_run_on_node", run):
        result = await _mod._run_following_links(MagicMock(), ["cat", "/tmp/none"], 10)
    assert result == (1, "", "realpath: /tmp/none: No such file or directory")
    assert run.await_count == 1


@pytest.mark.asyncio
async def test_a_program_that_reads_no_file_runs_as_written() -> None:
    run = AsyncMock(return_value=(0, "", ""))
    with patch.object(_mod, "_run_on_node", run):
        await _mod._run_following_links(MagicMock(), ["df", "-h", "/"], 10)
    run.assert_awaited_once()


#: Per program, words its rule refuses. None of them may get through as another option's value.
_REFUSED_WORDS = {
    "systemctl": ["-H", "-Hother", "--host=other", "-M", "--root=/tmp/x"],
    "journalctl": ["-f", "-D", "-M", "--file=/tmp/x", "--vacuum-size=1M", "--cursor-file=/tmp/x", "--rotate", "-xf"],
    "ping": ["-f", "-A", "-l", "-b", "-p"],
    "ss": ["-K", "-D", "-F", "-N", "--kill", "--diag=/tmp/x"],
    "top": ["-S", "-E", "-s"],
    "df": ["--sync", "--output"],
    "du": ["-X", "--files0-from=/tmp/x", "--exclude-from=/tmp/x"],
    "lsof": ["-D", "-r", "-F", "-k", "+D", "+m"],
    "ls": ["--hyperlink", "-D"],
    "head": ["--files0-from=/tmp/x"],
    "tail": ["-f", "-F", "--follow", "--pid=1"],
    "stat": ["--cached=never", "--files0-from=/tmp/x"],
}
#: What makes a line of each program acceptable, so that only the added words can refuse it.
_REST_OF_LINE = {"ping": ["-c", "1", "192.0.2.1"], "cat": ["/tmp/x"], "head": ["/tmp/x"], "tail": ["/tmp/x"]}


def _value_options(rule) -> list[str]:
    """Every option of *rule* that takes, or may take, a value."""
    letters = rule.valued + rule.attached + "".join(name for name in rule.optional if len(name) == 1)
    names = set(rule.long_valued) | set(rule.value_words) | {name for name in rule.optional if len(name) > 1}
    return sorted({f"-{letter}" for letter in letters} | names)


_PAIRS = [
    (program, option, refused)
    for program, rule in _mod.PROGRAM_RULES.items()
    for option in _value_options(rule)
    for refused in _REFUSED_WORDS.get(program, [])
]


def test_every_program_with_a_valued_option_is_covered() -> None:
    valued = {program for program, rule in _mod.PROGRAM_RULES.items() if _value_options(rule)}
    assert valued == set(_REFUSED_WORDS)


@pytest.mark.parametrize("program, option, refused", _PAIRS)
def test_a_refused_option_is_not_accepted_behind_a_valued_one(program: str, option: str, refused: str) -> None:
    with pytest.raises(NodeCommandRefused):
        check_program(program, [option, refused, *_REST_OF_LINE.get(program, [])])


@pytest.mark.parametrize(
    "command",
    [
        "journalctl -n -f",
        "journalctl -n --file=/tmp/x",
        "journalctl -xen --vacuum-time=1s",
        "journalctl --lines --rotate",
        "journalctl -b --file=/tmp/x",
        "journalctl -nf",
        "journalctl -n5x",
        "journalctl -b junk",
        "ping 192.0.2.1",
        "ping -c 101 192.0.2.1",
        "ping -c 0 192.0.2.1",
        "ping -c 1 -i 0.01 192.0.2.1",
        "ping -c 1 -w 3600 192.0.2.1",
        "ping -c 1 -s 70000 192.0.2.1",
        "ping -Ic 192.0.2.1",
        "ping -c 1 192.0.2.1 192.0.2.2",
        "service nginx status --status-all",
        "ls -",
    ],
)
def test_an_option_value_or_bound_outside_its_rule_is_refused(command: str) -> None:
    with pytest.raises(HTTPException):
        _validate_command(command)


@pytest.mark.asyncio
async def test_captured_output_is_capped() -> None:
    with patch.object(_mod, "_OUTPUT_LIMIT_BYTES", 10):
        exit_code, stdout, stderr = await _mod._run_command(["ls", "-l", "/"], 30)
    assert exit_code == 0
    assert len(stdout.encode()) == 10
    assert "output cut at 10 bytes" in stderr


@pytest.mark.asyncio
async def test_a_cancelled_request_stops_and_reaps_the_command() -> None:
    proc = await asyncio.create_subprocess_exec("sleep", "30", stdout=-1, stderr=-1)
    waiting = asyncio.ensure_future(_mod._collect_capped(proc, 30, "late"))
    await asyncio.sleep(0.1)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert proc.returncode is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("spent, second_timeout", [(4.5, 6), (10.0, None)])
async def test_resolving_and_reading_share_one_timeout(spent: float, second_timeout: int | None) -> None:
    clock, timeouts = [100.0], []

    async def run(node, tokens, timeout):
        timeouts.append(timeout)
        clock[0] += spent
        return 0, "/srv/a.log\n", ""

    fake_time = SimpleNamespace(monotonic=lambda: clock[0])
    with patch.object(_mod, "_run_on_node", run), patch.object(_mod, "time", fake_time):
        exit_code, _, _ = await _mod._run_following_links(MagicMock(), ["cat", "/tmp/a.log"], 10)
    assert timeouts == ([10] if second_timeout is None else [10, second_timeout])
    assert exit_code == (124 if second_timeout is None else 0)
