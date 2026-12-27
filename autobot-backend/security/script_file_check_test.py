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


def test_a_script_file_still_meets_the_blocking_patterns_before_it_is_rated_high():
    risk, reasons = _rated(
        "python /tmp/job.py > /dev/" + "sd" + "a"
    )  # a raw-disk redirect: FORBIDDEN, never approvable
    assert risk == CommandRisk.FORBIDDEN
    assert any(r.startswith("Dangerous pattern") for r in reasons)


def test_a_head_that_only_contains_an_interpreter_name_gets_a_verdict_not_a_keyerror():
    from security.script_file_check import script_file_findings

    assert script_file_findings(["env", "--help", "node;foo"]) == []
    assert script_file_findings(["node", "x.js"]) == [f"node {_REASON}"]


def test_a_find_exec_operand_ends_at_plus_only_after_the_placeholder():
    """GNU find: ``+`` ends an operand only as ``{} +``; a literal ``+`` (``env -u +``) keeps the operand going."""
    forbidden = lambda cmd: (_rated(cmd) or (None,))[0] == CommandRisk.FORBIDDEN  # noqa: E731
    assert forbidden("find . -maxdepth 0 -exec env -u + docker run --privileged alpine \\;")
    assert forbidden("find . -exec docker run --privileged alpine {} +")


def test_nested_find_exec_is_assessed_in_linear_work(monkeypatch):
    """An operand identical to its own segment is judged once, not twice per level (2**depth calls)."""
    from security import container_cli_check

    calls = []
    real = container_cli_check._line_findings

    def _counted(cmd, depth):
        calls.append(depth)
        return real(cmd, depth)

    monkeypatch.setattr(container_cli_check, "_line_findings", _counted)
    container_cli_check.container_cli_findings("find . -exec " * 30 + "true")
    assert len(calls) < 200


def test_find_exec_operands_are_cut_exactly_where_find_ends_them():
    """The operand scan alone (no whole-line scan can mask it): a literal ``+`` stays in, ``{} +`` ends it."""
    from security.docker_unwrap import find_exec_operands

    literal = ["find", ".", "-exec", "env", "-u", "+", "docker", "run", "alpine", ";", "-name", "x"]
    assert find_exec_operands(literal) == [["env", "-u", "+", "docker", "run", "alpine"]]
    placeholder = ["find", ".", "-exec", "echo", "{}", "+", "-name", "docker"]
    assert find_exec_operands(placeholder) == [["echo", "{}"]]


def test_a_quoted_separator_is_a_file_name_not_the_end_of_the_command():
    """``shlex`` drops the quotes: on a single segment a ``|`` token can only have been quoted."""
    risk, reasons = _rated("python '|'")
    assert risk == CommandRisk.HIGH and any(_REASON in r for r in reasons)


def test_a_shell_fed_by_a_pipe_after_the_double_dash_still_reads_stdin():
    """``bash -s -- -c x``: after ``--`` the ``-c`` is an argument, so the upstream container CLI is judged."""
    risk, _ = _rated("docker run --privileged alpine cat x | bash -s -- -c ignored")
    assert risk == CommandRisk.FORBIDDEN


@pytest.mark.parametrize(
    "cmd",
    [
        "node --eval='console.log(process.argv[1])' hello",  # the code is attached; ``hello`` is an argument
        "node --print=1 hello",
        "deno eval 'console.log(1)'",
        "bun run --eval 'console.log(1)'",
        "bash -s arg",  # the program is read from stdin; ``arg`` is a positional parameter
        "bash -s -- arg",
        "bash -xs arg",
    ],
)
def test_inline_stdin_and_runtime_subcommand_forms_keep_their_rating(cmd):
    assert _rated(cmd) is None


@pytest.mark.parametrize(
    "cmd, interpreter",
    [
        ("python '>job.py'", "python"),  # quoted: a file name, not a redirection
        ("python '>>job.py'", "python"),
        ('python ">job.py"', "python"),
        ('python ">"job.py', "python"),  # partly quoted: shlex still yields ``>job.py``
        ("python \\>\\>job.py", "python"),  # backslash-escaped
        ("deno run -r job.ts", "deno"),  # ``-r`` is ``--reload``, a boolean
        ("deno run -A --reload job.ts", "deno"),
        ("deno run job.ts", "deno"),
        ("bun run job.js", "bun"),
        ("bash -s < prog.sh", "bash"),  # ``-s`` does not hide a program fed from a file
        ("bash --rcfile=rc script.sh", "bash"),  # an attached value consumes no next token
        ("node --require=x job.js", "node"),
        ("python job.py > out.txt", "python"),
    ],
)
def test_these_forms_still_rate_the_file_high(cmd, interpreter):
    risk, reasons = _rated(cmd)
    assert risk == CommandRisk.HIGH
    assert reasons == [f"{interpreter} {_REASON}"]


@pytest.mark.parametrize("cmd", ["python >out.txt", "python 2>err.txt", "python --version &> /tmp/out"])
def test_an_unquoted_output_redirect_is_not_a_script_operand(cmd):
    assert _rated(cmd) is None


@pytest.mark.parametrize("cmd", ["python job.py", "curl http://localhost:8080/health"])
def test_a_configured_forbidden_command_stays_forbidden_not_high_or_safe(cmd):
    executor = SecureCommandExecutor()
    executor.policy.forbidden_commands = frozenset(executor.policy.forbidden_commands | {"python", "curl"})
    risk, reasons = executor.assess_command_risk(cmd)
    assert risk == CommandRisk.FORBIDDEN
    assert reasons == [f"Forbidden command: {cmd.split()[0]}"]


@pytest.mark.parametrize(
    "cmd",
    [
        "echo 'docker run --privileged alpine' | bash -s",  # control
        "echo 'docker run --privileged alpine' | bash -s 0<&0",  # ``<&N`` duplicates an fd: the pipe may still be read
        "echo 'docker run --privileged alpine' | bash <&3",
        "echo 'docker run --privileged alpine' | bash <&-",
        "echo 'docker run --privileged alpine' | bash 0<& 3",
        "echo 'docker run --privileged alpine' | bash -s < script.sh <&3",  # the last redirection decides
        "echo 'docker run --privileged alpine' | bash -s < /dev/stdin",  # the pipe itself
        "echo 'docker run --privileged alpine' | bash -s '<' script.sh",  # quoted: an argument
    ],
)
def test_a_shell_fed_by_a_pipe_stays_forbidden_when_stdin_is_only_duplicated_or_closed(cmd):
    risk, _ = _rated(cmd)
    assert risk == CommandRisk.FORBIDDEN


@pytest.mark.parametrize(
    "cmd",
    [
        "echo 'docker run --privileged alpine' | bash -s < script.sh",  # a file replaces stdin
        "echo 'docker run --privileged alpine' | bash -s 0< script.sh",
        "echo 'docker run --privileged alpine' | bash -s <&3 < script.sh",
        "echo 'docker run --privileged alpine' | bash <<< 'echo hi'",  # so does a herestring
    ],
)
def test_a_shell_whose_stdin_is_replaced_by_a_file_or_text_is_not_flagged_as_piped(cmd):
    assert not any("feeds a shell" in r for r in (_rated(cmd) or (None, []))[1])


@pytest.mark.parametrize("cmd", ["python <&3", "python 0<&0"])
def test_a_duplicated_stdin_fd_is_still_rated_high_for_an_interpreter(cmd):
    risk, reasons = _rated(cmd)
    assert risk == CommandRisk.HIGH
    assert reasons == [f"python {_REASON}"]


@pytest.mark.parametrize(
    "cmd, interpreter",
    [
        ('python ">"out.txt', "python"),  # the operator itself is quoted: a file name
        ("python '>job.py'", "python"),
        ("python \\>\\>job.py", "python"),
        ('python ">">x', "python"),  # a quoted operator before a bare one: still a file name
        ('python \\>"x"', "python"),
        ('python 2">"x', "python"),  # the fd prefix is bare but the operator is quoted
        ("python $'>'x", "python"),  # shlex reads ``$>x``: no redirect, a file name
    ],
)
def test_a_quoted_operator_is_a_file_name_and_stays_high(cmd, interpreter):
    risk, reasons = _rated(cmd)
    assert risk == CommandRisk.HIGH
    assert reasons == [f"{interpreter} {_REASON}"]


@pytest.mark.parametrize(
    "cmd",
    [
        'python --version >"out.txt"',
        "python --version >'out.txt'",
        'python --version 2>"err.txt"',
        "python --version >'\"'x",  # a bare operator; the target is the file named "x
    ],
)
def test_a_bare_operator_with_a_quoted_target_is_an_output_redirect(cmd):
    assert _rated(cmd) is None
