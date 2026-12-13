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


@pytest.mark.parametrize(
    "cmd, interpreter",
    [
        ("bash -e script.sh", "bash"),  # -e is errexit, not inline code
        ("sh -ex x.sh", "sh"),
        ("bash -E x.sh", "bash"),  # -E is errtrace
        ("python -E x.py", "python"),  # -E ignores PYTHON* env vars
        ("python -Werror x.py", "python"),  # the attached value of -W holds no flags
        ("python -W error x.py", "python"),
        ("python -Xdev x.py", "python"),
        ("bash -o errexit x.sh", "bash"),  # the value of -o is skipped as an operand, and holds no flag
        ("bash -eo pipefail x.sh", "bash"),
        ("node -r ./pre.js x.js", "node"),  # -r preloads a module on node
        ("perl -I lib x.pl", "perl"),
        ("ruby -E utf-8 x.rb", "ruby"),
        ("php -c php.ini x.php", "php"),  # -c is the ini path on php
        ("perl -mstrict x.pl", "perl"),  # -m is a module only for python
        ("perl -pi x.pl", "perl"),  # -i's value is attached only, so x.pl is the script, not -i's value
        ("perl -Mstrict x.pl", "perl"),
        ("ruby -x x.rb", "ruby"),
        ("ruby -Ku x.rb", "ruby"),
    ],
)
def test_an_option_that_is_not_inline_code_for_that_interpreter_still_rates_a_file_high(cmd, interpreter):
    risk, reasons = _rated(cmd)
    assert risk == CommandRisk.HIGH
    assert reasons == [f"{interpreter} {_REASON}"]


@pytest.mark.parametrize(
    "cmd",
    [
        "bash -ec 'ls'",
        "sh -c 'ls'",
        "php -r 'echo 1;'",
        "ruby -e 'p 1'",
        "perl -E 'say 1'",
        "perl -pi -e 's/a/b/' notes.txt",  # attached -i must not swallow the -e that follows
        "lua -e 'print(1)'",
        "node -p '1'",
    ],
)
def test_the_inline_flag_of_each_family_keeps_its_rating(cmd):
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
