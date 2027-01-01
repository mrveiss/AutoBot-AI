# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A service name with special characters reaches the service manager as one name (#24519)."""

import shlex
from unittest.mock import AsyncMock, patch

import pytest

from system_integration import SystemIntegration

_SPECIAL_NAMES = ["nginx", "it's", 'say"hi', "a b", "$HOME", "a;b", "a`b`", "first\nsecond", "-name"]


@pytest.mark.parametrize("name", _SPECIAL_NAMES)
def test_elevated_command_keeps_the_name_as_one_word(name) -> None:
    with patch("elevation_wrapper.execute_with_elevation", AsyncMock(return_value={"success": True})) as run:
        SystemIntegration()._manage_linux_service_elevated(name, "restart")

    assert run.call_args.args[0] == f"systemctl restart -- {shlex.quote(name)}"


def test_ordinary_name_is_unchanged() -> None:
    with patch("elevation_wrapper.execute_with_elevation", AsyncMock(return_value={"success": True})) as run:
        SystemIntegration()._manage_linux_service_elevated("nginx.service", "start")

    assert run.call_args.args[0] == "systemctl start -- nginx.service"


@pytest.mark.parametrize("name", _SPECIAL_NAMES)
def test_unelevated_command_passes_the_name_after_the_option_marker(name) -> None:
    with patch.object(SystemIntegration, "_run_command", return_value={"status": "success"}) as run:
        SystemIntegration()._manage_linux_service(name, "restart")

    assert run.call_args.args[0] == ["systemctl", "restart", "--", name]


@pytest.mark.parametrize(
    "name, quoted",
    [("Spooler", "'Spooler'"), ("it's", "'it''s'"), ("a\u2019b", "'a\u2019\u2019b'")],
)
def test_powershell_name_stays_inside_its_quotes(name, quoted) -> None:
    with patch.object(SystemIntegration, "_run_command", return_value={"status": "success"}) as run:
        SystemIntegration()._manage_windows_service(name, "stop")

    assert run.call_args.args[0] == ["powershell", f"Stop-Service -Name {quoted}"]
