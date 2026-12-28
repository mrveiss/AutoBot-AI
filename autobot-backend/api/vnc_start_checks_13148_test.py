# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A restart that could not start a server again stops nothing (#13148)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import vnc_manager, vnc_start_checks
from autobot_shared.ssot_vnc import VncSettings


def _home(tmp_path, monkeypatch, *, password: str | None, methods: str, missing: str | None = None) -> None:
    """A home whose password file holds *password* (``None``: no file), and both programs, without the *missing* one."""
    for name in ("VNC_SERVER_PROGRAM", "WEBSOCKIFY_PROGRAM"):
        if name != missing:
            (tmp_path / name).touch(mode=0o755)
        monkeypatch.setattr(vnc_start_checks, name, str(tmp_path / name))
    if password is not None:
        (tmp_path / ".vnc").mkdir()
        (tmp_path / ".vnc" / "passwd").write_text(password, encoding="utf-8")
    monkeypatch.setattr(vnc_start_checks.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("AUTOBOT_VNC_SECURITY_TYPES", methods)
    monkeypatch.setattr(vnc_start_checks, "config", SimpleNamespace(misc=VncSettings()))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("password", "methods", "missing", "named"),
    [
        ("x", "None", None, "AUTOBOT_VNC_SECURITY_TYPES"),
        (None, "VncAuth", None, "vncpasswd"),
        ("", "VncAuth", None, "vncpasswd"),
        ("x", "VncAuth", "VNC_SERVER_PROGRAM", "server program"),
        ("x", "VncAuth", "WEBSOCKIFY_PROGRAM", "proxy program"),
    ],
    ids=["a list without a password", "no password file", "an empty password file", "no server", "no proxy"],
)
async def test_a_restart_that_cannot_start_again_stops_nothing(
    tmp_path, monkeypatch, password, methods, missing, named
) -> None:
    _home(tmp_path, monkeypatch, password=password, methods=methods, missing=missing)
    stop, start = AsyncMock(), MagicMock()
    monkeypatch.setattr(vnc_manager.asyncio, "create_subprocess_exec", stop)
    monkeypatch.setattr(vnc_manager.subprocess, "run", start)

    for answer in (await vnc_manager.restart_vnc_server(admin_check=True), vnc_manager.start_vnc_server()):
        assert answer["status"] == "error" and named in answer["message"]
    stop.assert_not_awaited()
    start.assert_not_called()


def test_a_server_that_can_start_is_not_refused(tmp_path, monkeypatch) -> None:
    _home(tmp_path, monkeypatch, password="x", methods="VncAuth,TLSVnc")
    assert vnc_start_checks.vnc_start_refusal() is None


def test_a_directory_in_place_of_the_password_file_is_refused(tmp_path, monkeypatch) -> None:
    (tmp_path / ".vnc" / "passwd").mkdir(parents=True)
    _home(tmp_path, monkeypatch, password=None, methods="VncAuth")
    assert "vncpasswd" in vnc_start_checks.vnc_start_refusal()["message"]
