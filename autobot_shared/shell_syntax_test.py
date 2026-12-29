# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What only a shell would act on is found before a command is sent (#23786)."""

import pytest

from autobot_shared.shell_syntax import shell_feature, single_command_refusal


@pytest.mark.parametrize(
    "script, feature",
    [
        ("df -h && uptime", "&"),
        ("cd /tmp; ls", ";"),
        ("ps aux|head", "|"),
        ("ls > /tmp/x", ">"),
        ("uptime\ndf -h", "\n"),
        ('ls "$HOME"', "$"),
        ("ls `id`", "`"),
        ("ls /var/log/*.log", "*"),
        ("ls ~/logs", "~"),
    ],
)
def test_a_script_that_needs_a_shell_is_named(script: str, feature: str) -> None:
    assert shell_feature(script) == feature
    assert "needs a shell" in single_command_refusal(script)


@pytest.mark.parametrize(
    "script",
    ["df -h /", "uptime\n", "journalctl --since '2 hours ago'", "ls 'a|b'", "ls '$x'", "ls a~b", "ls a\\;b"],
)
def test_one_plain_command_is_accepted(script: str) -> None:
    assert shell_feature(script) is None
    assert single_command_refusal(script) == ""


def test_an_empty_script_is_refused() -> None:
    assert single_command_refusal("  ") == "a command is required"
