# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22929, #23123: an interpreter given a script file is HIGH risk, "runs a file that was not inspected"."""

import pytest

from autobot_shared.status_enums import CommandRisk
from secure_command_executor import SecureCommandExecutor, _check_argument_aware_risk
from security.docker_unwrap import SHELL_BINARIES
from security.script_file_check import INTERPRETERS

_REASON = "runs a file that was not inspected"


def _rated(cmd: str):
    return _check_argument_aware_risk(cmd)


@pytest.mark.parametrize(
    "cmd, interpreter",
    [
        ("python x.py", "python"),  # SAFE before #23123: ``python`` is in SAFE_COMMANDS
        ("python3 /tmp/x.py --flag", "python3"),
        ("python3.12 x.py", "python3.12"),
        ("node x.js", "node"),
        ("bash script.sh", "bash"),
        ("sh < file", "sh"),
        ("sh <file", "sh"),
        ("zsh -x script.zsh", "zsh"),
        ("perl x.pl", "perl"),
        ("ruby x.rb", "ruby"),
        ("python -B -W ignore x.py", "python"),  # options, and the value of -W, come before the script
        ("sudo python x.py", "python"),  # behind a wrapper
        ("env A=1 node x.js", "node"),
        ("python -- x.py", "python"),
        ("python < x.py", "python"),
    ],
)
def test_an_interpreter_given_a_script_file_is_high_with_the_named_reason(cmd, interpreter):
    risk, reasons = _rated(cmd)
    assert risk == CommandRisk.HIGH
    assert reasons == [f"{interpreter} {_REASON}"]


@pytest.mark.parametrize(
    "cmd",
    [
        "python -c 'print(1)'",  # inline code is inspected as before
        "python3 -c 'import os'",
        "bash -c 'ls -la'",
        "sh -xc 'ls'",
        "node -e 'console.log(1)'",
        "node --eval 'x'",
        "perl -ne 'print'",
        "python --version",
        "python -V",
        "node --version",
        "bash --version",
        "python -m pip list",  # a named module, not a file operand
        "python3 -mpytest",
        "python",  # no operand: reads stdin
        "sh -s",
        "python3 -",
        "python --version > /tmp/out",  # an output redirect is not a script
        "python --version 2>&1",
        "bash <<< 'echo hi'",  # the text is on the line
    ],
)
def test_inline_code_version_module_and_no_operand_keep_their_rating(cmd):
    assert _rated(cmd) is None


def test_the_check_reads_one_table_for_every_interpreter():
    """One rule for the class: the shells are the container check's table, plus the language runtimes."""
    assert SHELL_BINARIES <= INTERPRETERS
    assert {"python", "python3", "node", "perl", "ruby"} <= INTERPRETERS


@pytest.mark.parametrize("cmd", ["python x.py", "bash script.sh", "node x.js", "sh < file"])
def test_the_executor_rates_the_whole_line_high_so_approval_is_needed(cmd):
    """``HIGH`` is in the approval set of ``_handle_approval_flow``, so an unattended run refuses (``refuse_approval``)."""
    risk, reasons = SecureCommandExecutor().assess_command_risk(cmd)
    assert risk == CommandRisk.HIGH
    assert any(_REASON in r for r in reasons)


def test_a_chained_line_is_rated_by_its_script_segment():
    risk, _ = SecureCommandExecutor().assess_command_risk("echo hi && python x.py")
    assert risk == CommandRisk.HIGH


def test_a_container_escape_still_outranks_a_script_file():
    risk, _ = _rated("bash -c 'docker run --privileged alpine'")
    assert risk == CommandRisk.FORBIDDEN
