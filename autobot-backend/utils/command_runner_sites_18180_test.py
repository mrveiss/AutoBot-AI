# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What each caller of the shared command runner gets back (#18180).

No program is run: ``subprocess.run`` is stood in for, and each test reads what the site
hands to its caller and what it asks the child to be.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import system_integration
from agents import ac_poster, ac_verification_run
from api import vnc_manager
from constants.network_constants import NetworkConstants
from pki import generator
from pki.manager import PKIManager
from task_handlers import system_handlers
from tools import code_interpreter, tool_registry
from utils.timeout_migration_examples import ExistingOperationMigrator
from workers import audit_tasks

_TOKEN_ENV = {"GH_TOKEN": "tok-18180-value"}
_TIMED_OUT = subprocess.TimeoutExpired(["prog", "arg-18180"], 1)
_NOT_FOUND = FileNotFoundError(2, "No such file or directory")
_DENIED = PermissionError("denied: detail-18180")
_FAILURES = [_TIMED_OUT, _NOT_FOUND, _DENIED]


@pytest.fixture
def ran(monkeypatch) -> SimpleNamespace:
    """The next outcome of ``subprocess.run``, and how it was called."""
    box = SimpleNamespace(calls=[], code=0, out=b"", err=b"", error=None)

    def run(args, **kwargs):
        box.calls.append((args, kwargs))
        if box.error is not None:
            raise box.error
        return subprocess.CompletedProcess(args, box.code, box.out, box.err)

    monkeypatch.setattr(subprocess, "run", run)
    return box


# agents/ac_poster.py


def test_gh_read_gets_raw_stdout_and_trimmed_stderr(ran, tmp_path) -> None:
    ran.code, ran.out, ran.err = 3, b' {"body": "[HEAD]"}\n', b"  nope\n"

    answer = ac_poster._run_gh_capture(["issue", "view", "1"], env=_TOKEN_ENV, cwd=tmp_path)

    assert answer == (3, ' {"body": "[HEAD]"}\n', "nope")
    args, kwargs = ran.calls[0]
    assert args == ["gh", "issue", "view", "1"]
    assert (kwargs["env"], kwargs["cwd"], kwargs["timeout"]) == (_TOKEN_ENV, str(tmp_path), 60)


def test_gh_comment_sends_the_body_on_stdin(ran, tmp_path) -> None:
    ran.code, ran.err = 1, b"refused\n"

    answer = ac_poster._run_gh(["issue", "comment", "1"], body="the body", env=_TOKEN_ENV, cwd=tmp_path)

    assert answer == (1, "refused")
    assert ran.calls[0][1]["input"] == b"the body"
    assert ran.calls[0][1]["env"] == _TOKEN_ENV


@pytest.mark.parametrize("error", _FAILURES, ids=lambda e: type(e).__name__)
def test_gh_that_does_not_run_names_only_the_error_class(ran, tmp_path, caplog, error) -> None:
    ran.error = error
    said = f"gh invocation failed ({type(error).__name__})"
    with caplog.at_level(logging.DEBUG):
        assert ac_poster._run_gh_capture(["x"], env=_TOKEN_ENV, cwd=tmp_path) == (1, "", said)
        assert ac_poster._run_gh(["x"], body="b", env=_TOKEN_ENV, cwd=tmp_path) == (1, said)

    for hidden in (_TOKEN_ENV["GH_TOKEN"], "detail-18180", "arg-18180"):
        assert hidden not in caplog.text


# workers/audit_tasks.py


def test_audit_run_gets_the_streams_untouched_in_the_env_it_passed(ran) -> None:
    ran.code, ran.out, ran.err = 1, b"  a\n[J] b\n", b" warn \n"

    answer = audit_tasks._run(["gh", "x"], cwd="/home/user", env=_TOKEN_ENV)

    assert answer == (1, "  a\n[J] b\n", " warn \n")
    kwargs = ran.calls[0][1]
    assert (kwargs["env"], kwargs["cwd"], kwargs["timeout"]) == (_TOKEN_ENV, "/home/user", 60)


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (_TIMED_OUT, "Command timed out after 60s"),
        (_NOT_FOUND, "Command not found: gh"),
        (_DENIED, "Error executing command (PermissionError)"),
    ],
    ids=["timeout", "not found", "other"],
)
def test_audit_run_answers_one_and_no_exception_text(ran, error, said) -> None:
    ran.error = error
    assert audit_tasks._run(["gh", "x"], env=_TOKEN_ENV) == (1, "", said)


# api/vnc_manager.py


@pytest.fixture
def can_start(monkeypatch) -> list[str]:
    launched: list[str] = []
    monkeypatch.setattr(vnc_manager, "vnc_start_refusal", lambda: None)
    monkeypatch.setattr(vnc_manager, "_launch_websockify", lambda: launched.append("websockify"))
    return launched


@pytest.mark.parametrize(
    ("code", "error", "status", "message"),
    [
        (0, None, "started", "VNC server started successfully"),
        (1, None, "error", "VNC server failed to start; the log says why."),
        (0, _TIMED_OUT, "error", "VNC server start timeout"),
        (0, _NOT_FOUND, "error", "Operation failed"),
        (0, _DENIED, "error", "Operation failed"),
    ],
    ids=["started", "failed", "timeout", "not found", "other"],
)
def test_vnc_start_answers(ran, can_start, code, error, status, message) -> None:
    ran.code, ran.error = code, error

    assert vnc_manager.start_vnc_server() == {"status": status, "message": message}
    assert can_start == (["websockify"] if status == "started" else [])
    assert (ran.calls[0][1]["timeout"], ran.calls[0][1]["env"]) == (10, None)


@pytest.mark.parametrize(
    ("code", "err", "error", "answer"),
    [
        (0, b"", None, {"status": "success", "message": "Action completed"}),
        (1, b"[J] bad\n", None, {"status": "error", "message": "[J] bad\n"}),
        (1, b"", None, {"status": "error", "message": "Command failed"}),
        (0, b"", _TIMED_OUT, {"status": "error", "message": "Command timeout"}),
        (0, b"", _NOT_FOUND, {"status": "error", "message": "xdotool not installed"}),
        (0, b"", _DENIED, {"status": "error", "message": "Internal server error"}),
    ],
    ids=["done", "failed with text", "failed", "timeout", "not found", "other"],
)
def test_xdotool_answers_with_only_the_display_in_its_env(ran, code, err, error, answer) -> None:
    ran.code, ran.err, ran.error = code, err, error

    assert vnc_manager._run_xdotool_cmd(["key", "Return"]) == answer
    assert ran.calls[0][1]["env"] == {"DISPLAY": NetworkConstants.DESKTOP_DISPLAY}
    assert ran.calls[0][1]["timeout"] == 5


@pytest.mark.parametrize(
    "call",
    [
        lambda: vnc_manager._run_xdotool_cmd(["type", "typed-18180"]),
        lambda: system_integration.SystemIntegration().execute_system_command("echo typed-18180"),
    ],
    ids=["xdotool", "system command"],
)
def test_arguments_are_not_logged_when_the_program_does_not_start(ran, caplog, call) -> None:
    ran.error = PermissionError("denied")
    with caplog.at_level(logging.DEBUG):
        assert call()["status"] == "error"

    assert "PermissionError" in caplog.text
    assert "typed-18180" not in caplog.text


# pki/generator.py


@pytest.mark.parametrize(
    ("code", "err", "answer"),
    [
        (0, b"", (True, None)),
        (1, b"bad key\n", (False, "bad key\n")),
        (1, b"", (False, "Command '['openssl', 'x']' returned non-zero exit status 1.")),
    ],
    ids=["done", "failed with text", "failed"],
)
def test_openssl_answers(ran, code, err, answer) -> None:
    ran.code, ran.err = code, err
    assert generator._run_openssl_command(["openssl", "x"], "do it") == answer


@pytest.mark.parametrize(
    ("error", "raised"), [(_NOT_FOUND, FileNotFoundError), (_DENIED, OSError)], ids=["not found", "other"]
)
def test_openssl_that_does_not_run_still_raises(ran, error, raised) -> None:
    ran.error = error
    with pytest.raises(raised):
        generator._run_openssl_command(["openssl", "x"], "do it")


# system_integration.py


@pytest.mark.parametrize(
    ("code", "error", "answer"),
    [
        (0, None, {"status": "success", "output": "[HEAD] out", "error": "warn"}),
        (
            2,
            None,
            {"status": "error", "message": "Command failed with exit code 2", "output": "[HEAD] out", "error": "warn"},
        ),
        (0, _NOT_FOUND, {"status": "error", "message": "Command not found: prog", "output": "", "error": ""}),
        (
            0,
            _DENIED,
            {"status": "error", "message": "An unexpected error occurred", "output": "", "error": "Internal error"},
        ),
    ],
    ids=["done", "failed", "not found", "other"],
)
def test_system_command_answers(ran, code, error, answer) -> None:
    ran.code, ran.out, ran.err, ran.error = code, b"  [HEAD] out\n", b"warn\n", error

    assert system_integration.SystemIntegration()._run_command(["prog"]) == answer
    assert ran.calls[0][1]["shell"] is False


def test_only_execute_system_command_asks_for_the_shell(ran) -> None:
    system_integration.SystemIntegration().execute_system_command("ls | wc -l")

    args, kwargs = ran.calls[0]
    assert (args, kwargs["shell"]) == (["ls | wc -l"], True)


# tools/code_interpreter.py


def test_code_output_is_capped_by_bytes(ran) -> None:
    ran.out = b"\xff" * (code_interpreter.MAX_OUTPUT_BYTES)
    ran.err = b"e" * (code_interpreter.MAX_OUTPUT_BYTES + 1)

    answer = code_interpreter.execute_code("pass")

    assert answer["stderr"] == "e" * code_interpreter.MAX_OUTPUT_BYTES
    assert answer["truncated"] is True
    ran.err = b""
    assert code_interpreter.execute_code("pass")["truncated"] is False


@pytest.mark.parametrize("seconds", [0, -1])
def test_a_limit_of_no_time_is_not_read_as_no_limit(ran, seconds) -> None:
    code_interpreter.execute_code("pass", timeout_seconds=seconds)

    limit = ran.calls[0][1]["timeout"]
    assert limit is not None and 0 < limit < 1e-9


def test_code_that_cannot_be_run_names_only_the_error_class(ran) -> None:
    ran.error = _DENIED
    assert code_interpreter.execute_code("pass") == {
        "stdout": "",
        "stderr": "Execution error: PermissionError",
        "exit_code": 1,
        "truncated": False,
    }


# utils/timeout_migration_examples.py


def _one_test_report() -> dict:
    report = ExistingOperationMigrator._run_single_test(None, Path("some_test.py"))
    assert report.pop("duration") >= 0 and report.pop("timestamp")
    return report


@pytest.mark.parametrize(("code", "status"), [(0, "PASS"), (1, "FAIL")])
def test_example_run_reports_the_output_as_written(ran, code, status) -> None:
    ran.code, ran.out, ran.err = code, b" out\n", b" err\n"

    assert _one_test_report() == {
        "file": "some_test.py",
        "status": status,
        "output": " out\n",
        "errors": " err\n",
        "exit_code": code,
    }


@pytest.mark.parametrize(
    ("error", "status", "said"),
    [(_TIMED_OUT, "TIMEOUT", "Test timed out after "), (_DENIED, "ERROR", "Internal server error")],
    ids=["timeout", "other"],
)
def test_example_run_that_does_not_end(ran, error, status, said) -> None:
    ran.error = error
    report = _one_test_report()
    assert report["status"] == status and report["error"].startswith(said)


# Callers on the event loop hand the blocking runner to a worker thread.


class _Threads:
    """Records the thread each call arrives on, and answers *answer*."""

    def __init__(self, answer) -> None:
        self.seen: list[int] = []
        self.answer = answer

    def __call__(self, *args, **kwargs):
        self.seen.append(threading.get_ident())
        return self.answer

    def all_off_the_loop(self) -> bool:
        return bool(self.seen) and threading.get_ident() not in self.seen


@pytest.mark.asyncio
async def test_the_code_tool_runs_code_off_the_loop(monkeypatch) -> None:
    run = _Threads({"exit_code": 0})
    monkeypatch.setattr(tool_registry, "execute_code", run)

    await tool_registry.ToolRegistry.execute_code_tool(None, "pass")

    assert run.all_off_the_loop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "method"),
    [
        ("SystemQueryInfoHandler", "query_system_info"),
        ("SystemListServicesHandler", "list_services"),
        ("SystemManageServiceHandler", "manage_service"),
        ("SystemExecuteCommandHandler", "execute_system_command"),
    ],
)
async def test_system_tasks_run_commands_off_the_loop(handler: str, method: str) -> None:
    run = _Threads({"status": "success"})
    ctx = SimpleNamespace(
        worker=SimpleNamespace(system_integration=SimpleNamespace(**{method: run})),
        audit_log=lambda *args: None,
        require_payload_value=lambda key: "x",
    )

    await getattr(system_handlers, handler)().execute(ctx)

    assert run.all_off_the_loop()


@pytest.mark.asyncio
async def test_the_issue_is_read_off_the_loop(monkeypatch) -> None:
    read = _Threads(("", []))
    monkeypatch.setattr(ac_verification_run, "reset_env_cache", lambda: None)
    monkeypatch.setattr(ac_verification_run, "fetch_issue", read)
    monkeypatch.setattr(ac_verification_run, "verify_issue", _stop_here)

    with pytest.raises(asyncio.CancelledError):
        await ac_verification_run.verify_and_post(1)

    assert read.all_off_the_loop()


async def _stop_here(*args, **kwargs):
    raise asyncio.CancelledError


@pytest.mark.asyncio
async def test_certificates_are_generated_off_the_loop(monkeypatch) -> None:
    generate = _Threads(False)
    manager = PKIManager()
    monkeypatch.setattr(manager, "_validate_prerequisites", lambda: True)
    monkeypatch.setattr(manager.generator, "generate_all", generate)

    assert await manager.setup() is False
    assert generate.all_off_the_loop()
