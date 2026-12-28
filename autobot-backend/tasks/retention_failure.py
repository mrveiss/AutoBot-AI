# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How every retention task reports a run that ended in errors (#22352, #23087).

Celery records a returned dict as SUCCESS whatever it says, and nothing reads the result, so a partly
failed purge was only a log line. Raising makes the task state FAILURE; the counts ride in the exception.
"""

from typing import Any


class RetentionRunFailed(RuntimeError):
    """A retention run ended with ``errors > 0``; ``result`` holds the run counts."""

    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__(result)  # args == (result,) so Celery/pickle rebuilds via cls(result)
        self.result = result

    def __str__(self) -> str:
        return f"Retention run failed: {self.result}"


def fail_on_errors(result: dict[str, Any]) -> dict[str, Any]:
    """*result* unchanged after a clean run; raises :class:`RetentionRunFailed` when it counts errors."""
    if result.get("errors", 0) > 0:
        raise RetentionRunFailed(result)
    return result
