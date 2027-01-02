# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The time limits of a cross-language run, and the steps it could not finish (#22612)."""

import asyncio
import time
from typing import Any, Dict, List

from .models import CrossLangMatch

#: Share of the run limit kept free after the semantic step, to put the result together.
_CLOSING_SHARE = 0.05


class FileScanTimedOut(TimeoutError):
    """The file scan reached the caller's time limit: there is no result to keep."""


class RunLimitsMixin:
    """Lists the failed steps of a run and keeps the semantic step within the run's limit."""

    scan_limit_s: float | None
    semantic_limit_s: float | None
    _run_ends: float | None
    _failures: Dict[str, None]
    _find_semantic_matches: Any

    def _note_failure(self, what: str, error: Exception | None = None) -> None:
        """List a failed step for ``analysis.incomplete``: fixed words and the error's type, never its text."""
        self._failures[f"{what}: {type(error).__name__}" if error else what] = None

    def _semantic_time_left(self) -> float | None:
        """The semantic step's limit, or what is left of the run before its closing share when that is less."""
        if self._run_ends is None or self.scan_limit_s is None:
            return self.semantic_limit_s
        left = max(0.0, self._run_ends - time.time() - self.scan_limit_s * _CLOSING_SHARE)
        return left if self.semantic_limit_s is None else min(left, self.semantic_limit_s)

    async def _semantic_matches_in_time(self, python_patterns: list, ts_patterns: list) -> List[CrossLangMatch]:
        """The semantic step under its own limit, so that a slow one does not lose the other findings."""
        try:
            step = self._find_semantic_matches(python_patterns, ts_patterns)
            return await asyncio.wait_for(step, timeout=self._semantic_time_left())
        except (asyncio.TimeoutError, TimeoutError):
            self._note_failure("Semantic comparison did not finish in its time limit")
            return []
