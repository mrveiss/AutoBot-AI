# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Code Interpreter Tool

Model-callable Python sandbox that executes code in a subprocess and returns
stdout/stderr.  The caller (AgentLoop) must gate execution behind the
SENSITIVE_TOOLS approval workflow — code_interpreter is listed there.

Security notes:
- Runs code as the current OS user; no sandboxing beyond what the OS provides.
- Stdout and stderr are each truncated to MAX_OUTPUT_BYTES (10 KB) so a
  runaway print loop cannot flood the agent context window.
- The temp file is always removed after execution, even on timeout/error.
"""

import os
import sys
import tempfile
from typing import Any, Dict

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from services.tool_output_filter import get_tool_output_filter
from utils.command_utils import CommandResult, execute_command_sync

logger = get_logger(__name__)

MAX_OUTPUT_BYTES = 10 * 1024  # 10 KB per stream
# A limit of 0 or less expires at once; the runner reads 0 as "no limit".
_EXPIRED_AT_ONCE_S = sys.float_info.min


def _failed_run(message: str) -> Dict[str, Any]:
    return {"stdout": "", "stderr": message, "exit_code": 1, "truncated": False}


def _finished_run(result: CommandResult) -> Dict[str, Any]:
    """Cap both streams by bytes, then filter stdout."""
    raw_stdout, raw_stderr = result.stdout_bytes, result.stderr_bytes
    stdout_text = get_tool_output_filter().prepare_and_filter(
        "python", raw_stdout[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
    )
    return {
        "stdout": stdout_text,
        "stderr": raw_stderr[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace"),
        "exit_code": result.return_code,
        "truncated": len(raw_stdout) > MAX_OUTPUT_BYTES or len(raw_stderr) > MAX_OUTPUT_BYTES,
    }


def execute_code(code: str, timeout_seconds: int = 30) -> Dict[str, Any]:
    """Execute Python code in a subprocess and return stdout/stderr.

    Args:
        code: Python source code to execute.
        timeout_seconds: Wall-clock timeout for the subprocess (default 30 s).

    Returns:
        Dict with keys:
            stdout     (str)  – captured standard output (≤ 10 KB)
            stderr     (str)  – captured standard error  (≤ 10 KB)
            exit_code  (int)  – process exit code (1 on timeout/error)
            truncated  (bool) – True when either stream was truncated
    """
    tmp_path: str = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".py",
            delete=False,
            encoding="utf-8",
        ) as tmp:
            tmp.write(code)
            tmp_path = tmp.name

        # uses sys.executable; tmp_path is a controlled temp file written by this process
        result = execute_command_sync(
            [sys.executable, tmp_path],
            timeout=None if timeout_seconds is None else max(timeout_seconds, _EXPIRED_AT_ONCE_S),
            raw_output=True,
            redact_errors=True,
        )
        if result.status == "timeout":
            logger.warning("code_interpreter: execution timed out after %ss", timeout_seconds)
            return _failed_run(f"Execution timed out after {timeout_seconds} seconds.")
        if result.error_type:
            return _failed_run(f"Execution error: {result.error_type}")
        return _finished_run(result)

    except Exception as exc:
        logger.error("code_interpreter: unexpected error: %s", describe_failure(exc))
        return _failed_run(f"Execution error: {type(exc).__name__}")
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


#: Tool schema for LLM tool-call registration.
CODE_INTERPRETER_SCHEMA: Dict[str, Any] = {
    "name": "code_interpreter",
    "description": "Execute Python code and return stdout/stderr",
    "parameters": {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "description": "Python source code to execute.",
            },
            "timeout_seconds": {
                "type": "integer",
                "description": "Maximum execution time in seconds (default 30).",
                "default": 30,
            },
        },
        "required": ["code"],
    },
}
