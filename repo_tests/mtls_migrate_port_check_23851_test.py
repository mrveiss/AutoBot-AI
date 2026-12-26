# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The mTLS cutover stops before it changes anything when the plain port line is not the configured one (#23851).

Its ``sed`` edits one exact line. On another port it changed nothing, and the tool still reported the plain port
as disabled.
"""

from __future__ import annotations

import asyncio
import importlib
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from repo_tests._paths import repo_root

from autobot_shared.testkit.module_loader import load_module_from_path

_TOOL = repo_root() / "autobot-infrastructure" / "shared" / "scripts" / "security" / "mtls-migrate.py"


@pytest.fixture(scope="module")
def mod():
    pytest.importorskip("asyncssh")
    return load_module_from_path("mtls_migrate_23851", _TOOL)


@pytest.mark.parametrize(
    ("config", "passes"),
    [
        ("bind *\nport {plain}\n", True),
        ("port {plain}\nport 0\n", True),
        ("bind *\n", False),
        ("port 7000\n", False),
        ("port {plain}\nport 7000\n", False),
        ("port {plain}\n  Port 7000\n", False),
        ("port {plain}\ntls-port 7000\n", True),
    ],
)
def test_only_a_port_line_the_sed_can_edit_passes(
    mod, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config: str, passes: bool
) -> None:
    monkeypatch.setattr(mod, "_PLAIN_PORT", 6390)  # never one of the other ports above, whatever is configured
    path = tmp_path / "redis.conf"
    path.write_text(config.replace("{plain}", str(mod._PLAIN_PORT)), encoding="utf-8")
    command = mod._plain_port_check(str(path)).replace("sudo ", "")
    assert (subprocess.run(["sh", "-c", command], timeout=10).returncode == 0) is passes  # noqa: S603, S607


@pytest.mark.parametrize("before", ["bind *\nport 7000\nsave 60 1\n", "bind *\n  Port 7000", "bind *\n"])
def test_dual_auth_leaves_a_config_the_cutover_accepts(mod, tmp_path: Path, before: str) -> None:
    """It added its port line below the old one, and the cutover then refused the file."""
    producer = importlib.import_module("pki.configurator")
    path, snippet = tmp_path / "redis.conf", tmp_path / "tls.conf"
    path.write_text(before, encoding="utf-8")
    snippet.write_text(producer._build_redis_tls_config("/certs"), encoding="utf-8")
    for command in (producer._append_replacing_port(str(snippet), str(path)), mod._plain_port_check(str(path))):
        subprocess.run(["sh", "-c", command.replace("sudo ", "")], timeout=10, check=True)  # noqa: S603, S607
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "bind *"
    assert [line for line in lines if line.lower().split()[:1] == ["port"]] == [f"port {mod._PLAIN_PORT}"]
    assert lines.index(f"port {mod._PLAIN_PORT}") < lines.index("# TLS Configuration (AutoBot PKI)")
    assert ("save 60 1" in lines) is ("save 60 1" in before)


@pytest.mark.parametrize(
    ("before", "snippet_text"),
    [("", "port 1\ntls-port 2\n"), ("bind *\nport 7000\n", None), ("bind *\nport 7000\n", "tls-port 2\n")],
    ids=["empty config", "no snippet", "snippet without a plain port"],
)
def test_a_config_that_did_not_get_the_block_is_left_as_it_was(tmp_path: Path, before: str, snippet_text) -> None:
    """``sed`` succeeds without the snippet, and the config then lost its port line and got none."""
    pytest.importorskip("asyncssh")
    path, snippet = tmp_path / "redis.conf", tmp_path / "tls.conf"
    path.write_text(before, encoding="utf-8")
    if snippet_text is not None:
        snippet.write_text(snippet_text, encoding="utf-8")
    command = importlib.import_module("pki.configurator")._append_replacing_port(str(snippet), str(path))
    result = subprocess.run(["sh", "-c", command.replace("sudo ", "")], timeout=10)  # noqa: S603, S607
    assert result.returncode != 0
    assert path.read_text(encoding="utf-8") == before
    assert {entry.name for entry in tmp_path.iterdir()} <= {path.name, snippet.name}, "the edited copy is removed"


@pytest.mark.parametrize("fails", [False, True])
def test_each_run_uploads_to_a_file_of_its_own_and_removes_it(fails: bool) -> None:
    pytest.importorskip("asyncssh")
    producer = importlib.import_module("pki.configurator")
    commands: list[str] = []

    async def run(command: str, check: bool = False):
        commands.append(command)
        if fails and command.startswith("{"):
            raise OSError("the edit failed")
        return SimpleNamespace(stdout="/tmp/tmp.own\n", returncode=0)  # noqa: S108 - never opened

    conn = MagicMock(run=run)
    sftp = conn.start_sftp_client.return_value = MagicMock(
        __aenter__=AsyncMock(), __aexit__=AsyncMock(return_value=False)
    )
    upload = MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock(return_value=False))
    sftp.__aenter__.return_value = MagicMock(open=MagicMock(return_value=upload))
    outcome = asyncio.run(asyncio.wait_for(_settled(producer._write_tls_config_to_redis(conn, "port 1\n")), 10))
    assert isinstance(outcome, OSError) is fails
    assert commands[0] == "mktemp"
    assert "/tmp/tmp.own" in commands[1]  # noqa: S108
    assert commands[2:] == ["rm -f /tmp/tmp.own"]


async def _settled(work):
    """The exception ``work`` raised, or None."""
    return (await asyncio.gather(work, return_exceptions=True))[0]


def test_a_failed_check_changes_nothing_and_rolls_nothing_back(mod) -> None:
    conn = MagicMock()
    conn.run = AsyncMock(return_value=SimpleNamespace(returncode=1, stdout="", stderr=""))
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=conn)
    session.__aexit__ = AsyncMock(return_value=False)
    migration = mod.MTLSMigration.__new__(mod.MTLSMigration)
    migration.config = SimpleNamespace(ssh_user="u", ssh_key_path="k")
    migration.rollback_redis_full = AsyncMock()
    with patch("asyncssh.connect", return_value=session):
        assert asyncio.run(migration._execute_disable_password_cutover()) is False
    conn.run.assert_awaited_once_with(mod._plain_port_check(mod.REDIS_STACK_CONFIG_PATH))
    migration.rollback_redis_full.assert_not_awaited()


def test_without_a_redis_address_the_tool_stops_before_any_change(mod, monkeypatch: pytest.MonkeyPatch) -> None:
    """It used an invented address instead (#23865)."""
    monkeypatch.setattr(mod, "VM_DEFINITIONS", {"redis": "redis.invalid"})
    assert mod._redis_host() == "redis.invalid"
    migration = MagicMock()
    monkeypatch.setattr(mod, "VM_DEFINITIONS", {})
    monkeypatch.setattr(mod, "MTLSMigration", lambda: migration)
    monkeypatch.setattr("sys.argv", ["mtls-migrate.py", "--phase", "redis-dual-auth"])
    with pytest.raises(SystemExit, match="No Redis address is defined"):
        asyncio.run(mod.main())
    assert migration.mock_calls == []
