# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one transient retry for a Python script that shells out to ``gh`` (#22830).

Sibling of ``scripts/lib/retry.sh`` (#22828): ``run_gh(args)`` is ``retry_gh`` for Python. It carries no copy of
what "transient" means; the pattern is read from ``GH_TRANSIENT_ERE`` in ``retry.sh``, its one home, so the shell
and Python sides cannot drift. ``gh`` exits 1 for every error, so the class is read off its message, as in the shell.

A call that is NOT safe to repeat (``gh issue create``: a 502 can arrive after the server acted) passes ``landed``,
the Python form of ``RETRY_LANDED_FN``. Before each repeat it runs: ``True`` = the earlier attempt already took
effect, stop with success; ``False`` = it did not, repeat; raising = cannot tell, stop with the attempt's own failure.

Stdlib only: the scripts that import this run in a bare interpreter.
"""

from __future__ import annotations

import functools
import logging
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional, Sequence

logger = logging.getLogger(__name__)

RETRY_LIB = Path(__file__).resolve().parent / "retry.sh"
#: Same variables, same defaults as ``retry_gh``: tries, and seconds waited (times the attempt number) between them.
#: Read on each ``run_gh`` call, not at import: a bad value falls back to the default, as ``${VAR:-5}`` would.
DEFAULT_ATTEMPTS = 5
DEFAULT_BACKOFF_SECONDS = 5.0

#: One ``GH_TRANSIENT_ERE=...`` line of retry.sh: the first single-quoted, the rest appended to the variable itself.
_ASSIGNMENT = re.compile(r"""^GH_TRANSIENT_ERE=(?:'(?P<first>[^']*)'|"\$\{GH_TRANSIENT_ERE\}(?P<more>[^"]*)")\s*$""")

#: Errors a ``landed`` check may raise that mean "could not look": the repeat is then not made.
LANDED_CHECK_ERRORS = (RuntimeError, OSError, subprocess.SubprocessError, ValueError)


@functools.lru_cache(maxsize=1)
def transient_pattern() -> "re.Pattern[str]":
    """``GH_TRANSIENT_ERE`` as read from retry.sh. Raises when it is not there: a retry on no pattern is no retry."""
    parts = []
    for line in RETRY_LIB.read_text(encoding="utf-8").splitlines():
        found = _ASSIGNMENT.match(line)
        if found:
            parts.append(found.group("first") if found.group("first") is not None else found.group("more"))
    if not parts:
        raise RuntimeError(f"GH_TRANSIENT_ERE not found in {RETRY_LIB}")
    return re.compile("".join(parts), re.MULTILINE)


_RATE_ASSIGNMENT = re.compile(r"^GH_RATE_LIMITED_ERE='(?P<ere>[^']*)'\s*$")


@functools.lru_cache(maxsize=1)
def rate_limited_pattern() -> "re.Pattern[str]":
    """``GH_RATE_LIMITED_ERE`` as read from retry.sh (#22968). Raises when it is not there."""
    for line in RETRY_LIB.read_text(encoding="utf-8").splitlines():
        found = _RATE_ASSIGNMENT.match(line)
        if found:
            return re.compile(found.group("ere"), re.MULTILINE)
    raise RuntimeError(f"GH_RATE_LIMITED_ERE not found in {RETRY_LIB}")


def is_rate_limited_gh_failure(output: str) -> bool:
    """True when *output* reads as a spent primary API quota: not transient, a retry seconds later cannot help."""
    return rate_limited_pattern().search(output) is not None


def _env_number(name: str, default: float, kind: Callable[[str], float]) -> float:
    """``kind($name)``; *default* when it is unset, empty or unreadable."""
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        value = kind(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value < 0:  # `inf` would hang the backoff, `nan` and negatives misbehave
        logger.warning("gh retry: %s=%r is not a usable number; using %s", name, raw, default)
        return default
    return value


def is_transient_gh_failure(output: str) -> bool:
    """True when *output* (a failed ``gh`` call's stdout and stderr) reads as a transient failure."""
    return transient_pattern().search(output) is not None


def _landed_verdict(landed: Callable[[], bool]) -> Optional[bool]:
    """``landed()``, or None when the check itself failed (cannot tell)."""
    try:
        return bool(landed())
    except LANDED_CHECK_ERRORS as exc:
        logger.warning("gh retry: cannot tell whether the failed attempt took effect (%r); not repeating it", exc)
        return None


def _attempt(
    cmd: list[str], timeout: Optional[float], runner: Optional[Callable[..., "subprocess.CompletedProcess[str]"]]
) -> "tuple[Optional[subprocess.CompletedProcess[str]], Optional[subprocess.CalledProcessError]]":
    """One run of *cmd*: ``(result, None)`` on success, ``(None, error)`` on a non-zero exit."""
    run = runner or subprocess.run  # resolved per call: a test that patches subprocess.run must be seen
    try:
        return run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=timeout, check=True), None
    except subprocess.CalledProcessError as exc:
        return None, exc


def _reads_transient(error: subprocess.CalledProcessError) -> bool:
    """Whether *error* is transient; False when the pattern cannot be loaded, so the original failure surfaces."""
    try:
        return is_transient_gh_failure(f"{error.stdout or ''}\n{error.stderr or ''}")
    except (RuntimeError, OSError, ValueError, re.error) as exc:  # missing, unreadable or corrupt retry.sh
        logger.error("gh retry: transient pattern unavailable (%r); not retrying, surfacing the gh failure", exc)
        return False


def _reads_rate_limited(error: subprocess.CalledProcessError) -> bool:
    """Whether *error* is a spent primary quota; False when the pattern cannot be loaded, so the failure surfaces."""
    try:
        return is_rate_limited_gh_failure(f"{error.stdout or ''}\n{error.stderr or ''}")
    except (RuntimeError, OSError, ValueError, re.error) as exc:  # missing, unreadable or corrupt retry.sh
        logger.error("gh retry: rate-limit pattern unavailable (%r); surfacing the gh failure", exc)
        return False


def _repeat_verdict(
    error: subprocess.CalledProcessError,
    attempt: int,
    tries: int,
    pause: float,
    sleep: Callable[[float], None],
    landed: Optional[Callable[[], bool]],
) -> Optional[bool]:
    """After a failed attempt: False = repeat it, True = it already took effect, None = stop with this failure."""
    if _reads_rate_limited(error):
        # A workflow command must start its line, which a log record's prefix would break: write it plainly.
        sys.stderr.write(
            f"::error title=rate limited::{error.cmd[:2]} hit the GitHub API rate limit; the quota resets hourly, "
            "so it is not retried. This is a spent quota, not a code failure: re-run after the reset.\n"
        )
        return None
    if attempt >= tries or not _reads_transient(error):
        return None
    logger.warning("gh retry: attempt %d/%d of %s failed transiently; retrying", attempt, tries, error.cmd[:2])
    sleep(attempt * pause)
    return _landed_verdict(landed) if landed is not None else False


def _final_failure(
    cmd: list[str], error: subprocess.CalledProcessError, check: bool
) -> "subprocess.CompletedProcess[str]":
    if check:
        raise error
    return subprocess.CompletedProcess(cmd, error.returncode, error.stdout or "", error.stderr or "")


def run_gh(
    args: Sequence[str],
    *,
    timeout: Optional[float] = None,
    check: bool = True,
    landed: Optional[Callable[[], bool]] = None,
    attempts: Optional[int] = None,
    backoff: Optional[float] = None,
    sleep: Callable[[float], None] = time.sleep,
    runner: Optional[Callable[..., "subprocess.CompletedProcess[str]"]] = None,
) -> "subprocess.CompletedProcess[str]":
    """``gh *args`` as ``subprocess.run(..., capture_output=True, text=True, check=check)``, repeated while transient.

    A failure that is not transient returns at once; so does a timeout (``TimeoutExpired`` is the caller's to read).
    """
    if attempts is None:
        attempts = int(_env_number("GH_RETRY_ATTEMPTS", DEFAULT_ATTEMPTS, int))
    tries = max(1, attempts)
    pause = _env_number("GH_RETRY_BACKOFF_SECONDS", DEFAULT_BACKOFF_SECONDS, float) if backoff is None else backoff
    cmd = ["gh", *args]
    for attempt in range(1, tries + 1):
        result, error = _attempt(cmd, timeout, runner)
        if error is None:
            return result  # type: ignore[return-value]
        verdict = _repeat_verdict(error, attempt, tries, pause, sleep, landed)
        if verdict:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if verdict is None:
            break
    return _final_failure(cmd, error, check)
