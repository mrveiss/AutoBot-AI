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
def test_only_a_port_line_the_sed_can_edit_passes(mod, tmp_path: Path, config: str, passes: bool) -> None:
    path = tmp_path / "redis.conf"
    path.write_text(config.replace("{plain}", str(mod._PLAIN_PORT)), encoding="utf-8")
    command = mod._plain_port_check(str(path)).replace("sudo ", "")
    assert (subprocess.run(["sh", "-c", command], timeout=10).returncode == 0) is passes  # noqa: S603, S607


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
