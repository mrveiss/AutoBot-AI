# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the outcome of a command looks like (#18180).

One ``CommandResult`` and one mapping for a finished, timed-out or unlaunched command.
``utils.command_utils`` builds both of its entry points (async and sync) on these.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure

# ESC-introduced sequences only: command output is often git, JSON or prose, where
# the terminal cleaner eats "[HEAD]" (#18180, owner decision: option A).
from utils.encoding_utils import normalize_line_endings, strip_ansi_escapes

logger = get_logger(__name__)


@dataclass
class CommandResult:
    """Result of a command execution."""

    stdout: str
    stderr: str
    return_code: int
    status: str  # "success", "error", "timeout"
    #: Why the command gave no exit code of its own (exception class name), else "".
    error_type: str = ""
    #: The streams as the command wrote them.
    stdout_bytes: bytes = field(default=b"", repr=False)
    stderr_bytes: bytes = field(default=b"", repr=False)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for backward compatibility."""
        return {
            "stdout": self.stdout,
            "stderr": self.stderr,
            "return_code": self.return_code,
            "status": self.status,
        }


def _decode(data: bytes, raw_output: bool) -> str:
    text = data.decode("utf-8", errors="replace")
    if raw_output:
        return normalize_line_endings(text)  # as subprocess text mode reads it
    return strip_ansi_escapes(text).strip()


def command_output_result(stdout: bytes, stderr: bytes, return_code: int, raw_output: bool = False) -> CommandResult:
    """The result of a command that ran to its end (#620).

    With ``raw_output`` the text is only decoded: no escape removal and no trim.
    """
    return CommandResult(
        stdout=_decode(stdout, raw_output),
        stderr=_decode(stderr, raw_output),
        return_code=return_code,
        status="success" if return_code == 0 else "error",
        stdout_bytes=stdout,
        stderr_bytes=stderr,
    )


def command_timeout_result(args: List[str], timeout: float, redact: bool = False) -> CommandResult:
    """The result of a command that ran out of time (#620). ``redact`` leaves the arguments out."""
    command = "" if redact else f": {' '.join(args)}"
    return CommandResult(
        stdout="",
        stderr=f"Command timed out after {timeout}s{command}",
        return_code=-1,
        status="timeout",
        error_type="TimeoutExpired",
    )


def command_error_result(
    args: List[str], error: Exception, redact: bool = False, logged: str | None = None
) -> CommandResult:
    """The result of a command that did not launch: 127 when not found, else 1 (#620, #18180).

    ``redact`` keeps the exception text out of the result and the log. The log names the program, or
    ``logged`` when given; arguments are not logged.
    """
    name = args[0] if args else "unknown"
    if isinstance(error, FileNotFoundError):
        return CommandResult(
            stdout="",
            stderr=f"Command not found: {name}",
            return_code=127,
            status="error",
            error_type=type(error).__name__,
        )
    if redact:
        logger.error("Error executing command %s: %s", logged or name, describe_failure(error))
        message = f"Error executing command ({type(error).__name__})"
    else:
        logger.error("Error executing command %s: %s", logged or name, error)
        message = f"Error executing command: {error}"
    return CommandResult(stdout="", stderr=message, return_code=1, status="error", error_type=type(error).__name__)
