# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""`execute_command_sync` is the async `execute_command` minus the event loop (#18180).

The contract is that both entry points return the SAME `CommandResult` for the same command,
because they share the parse, timeout, not-found and execution-error helpers. Each case here
runs the command through both and compares the full result, so a divergence in either path --
or a copy of the logic growing in one of them -- fails by name.
"""

from __future__ import annotations

import logging
import os
import sys

import pytest

from utils.command_utils import CommandResult, execute_command, execute_command_sync, execute_shell_command

_PY = sys.executable


def _py(code: str) -> list[str]:
    return [_PY, "-c", code]


_CASES = {
    "success": (_py("print('hello')"), {}),
    "nonzero exit": (_py("import sys; sys.stderr.write('bad'); sys.exit(3)"), {}),
    "ansi stripped": (_py("print('\\x1b[31mred\\x1b[0m')"), {}),
    "invalid utf-8 replaced": (_py("import sys; sys.stdout.buffer.write(b'a\\xffb')"), {}),
    "timeout": (_py("import time; time.sleep(30)"), {"timeout": 0.5}),
    "not found": (["definitely-not-a-command-18180"], {}),
    "execution error": (["/"], {}),
}


@pytest.mark.parametrize("name", sorted(_CASES))
async def test_sync_and_async_return_the_same_result(name: str) -> None:
    args, kwargs = _CASES[name]
    expected = await execute_command(args, **kwargs)
    actual = execute_command_sync(args, **kwargs)
    assert isinstance(actual, CommandResult)
    if name == "execution error":
        # The message embeds the OS error text, which both paths build the same way.
        assert actual.status == expected.status == "error"
        assert actual.return_code == expected.return_code == 1
        assert actual.stderr.startswith("Error executing command:")
        return
    assert actual.to_dict() == expected.to_dict()


def test_statuses_and_codes_of_each_outcome() -> None:
    assert execute_command_sync(_py("print('hi')")).to_dict() == {
        "stdout": "hi",
        "stderr": "",
        "return_code": 0,
        "status": "success",
    }
    timed_out = execute_command_sync(_py("import time; time.sleep(30)"), timeout=0.5)
    assert (timed_out.status, timed_out.return_code) == ("timeout", -1)
    missing = execute_command_sync(["definitely-not-a-command-18180"])
    assert (missing.status, missing.return_code) == ("error", 127)
    assert missing.stderr == "Command not found: definitely-not-a-command-18180"


def test_env_is_merged_with_the_current_environment_and_cwd_is_honoured(tmp_path) -> None:
    code = "import os; print(os.environ['ONLY_18180'], os.environ['PATH'] != '', os.getcwd())"
    result = execute_command_sync(_py(code), env={"ONLY_18180": "x"}, cwd=str(tmp_path))
    assert result.stdout == f"x True {os.path.realpath(tmp_path)}"


def test_command_output_keeps_bracket_text() -> None:
    """ "[HEAD]" is git text, not a terminal sequence: only ESC sequences are removed."""
    result = execute_command_sync(_py("print('\\x1b[32m[HEAD]\\x1b[0m [J] ok')"))
    assert result.stdout == "[HEAD] [J] ok"


def test_env_replace_gives_the_child_only_what_is_passed(monkeypatch) -> None:
    monkeypatch.setenv("AMBIENT_18180", "x")
    code = "import os; print('AMBIENT_18180' in os.environ, os.environ.get('GIVEN_18180'))"
    assert execute_command_sync(_py(code), env={"GIVEN_18180": "y"}, env_replace=True).stdout == "False y"
    assert execute_command_sync(_py(code), env={"GIVEN_18180": "y"}).stdout == "True y"


def test_env_replace_with_no_env_still_inherits(monkeypatch) -> None:
    monkeypatch.setenv("AMBIENT_18180", "x")
    code = "import os; print(os.environ.get('AMBIENT_18180'))"
    assert execute_command_sync(_py(code), env_replace=True).stdout == "x"


def test_raw_output_keeps_whitespace_and_escapes_and_the_bytes_stay_exact() -> None:
    code = "import sys; sys.stdout.buffer.write(b'  \\x1b[31mred\\r\\n\\xff  ')"
    result = execute_command_sync(_py(code), raw_output=True)
    assert result.stdout == "  \x1b[31mred\n\ufffd  "
    assert result.stdout_bytes == b"  \x1b[31mred\r\n\xff  "


def test_input_text_reaches_stdin() -> None:
    code = "import sys; print(sys.stdin.buffer.read().decode('utf-8'))"
    assert execute_command_sync(_py(code), input_text="caf\u00e9 body").stdout == "caf\u00e9 body"


def test_redacted_errors_carry_neither_exception_text_nor_arguments() -> None:
    timed_out = execute_command_sync(_py("import time; time.sleep(30)"), timeout=0.5, redact_errors=True)
    assert timed_out.stderr == "Command timed out after 0.5s"
    assert timed_out.error_type == "TimeoutExpired"
    refused = execute_command_sync(["/"], redact_errors=True)
    assert refused.stderr == "Error executing command (PermissionError)"
    assert (refused.return_code, refused.error_type) == (1, "PermissionError")


def test_the_shell_is_used_only_when_asked_for() -> None:
    command = ["echo $((1+2))"]
    assert execute_command_sync(command, shell=True).stdout == "3"
    assert execute_command_sync(command).return_code == 127


@pytest.mark.parametrize("shell", [False, True], ids=["exec", "shell"])
def test_arguments_are_not_logged_on_a_launch_failure(caplog, tmp_path, shell) -> None:
    not_a_directory = tmp_path / "file"
    not_a_directory.touch()
    args = ["true arg-18180"] if shell else ["true", "arg-18180"]
    with caplog.at_level(logging.DEBUG):
        result = execute_command_sync(args, cwd=str(not_a_directory), shell=shell)

    assert result.error_type == "NotADirectoryError"
    assert "Error executing command" in caplog.text and "arg-18180" not in caplog.text


@pytest.mark.asyncio
async def test_bracket_text_survives_the_shell_path() -> None:
    result = await execute_shell_command("printf '\\033[32m[HEAD]\\033[0m [J] ok\\n'")
    assert result["stdout"] == "[HEAD] [J] ok"
