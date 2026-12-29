# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Repeat a round that reports failure by returning it, on the shared retry mechanism (#17855)."""

import math
from typing import Awaitable, Callable, Tuple, TypeVar

from autobot_shared.retry_mechanism import RetryExhaustedError, RetryMechanism, RetryPolicy, RetryStrategy

T = TypeVar("T")


class _NoResult(Exception):
    """A round produced nothing. The message stays empty, so the reason is never logged by the mechanism."""


async def retry_rounds(
    one_round: Callable[[int], Awaitable[Tuple[T | None, Exception | None]]],
    *,
    max_attempts: int,
    base_delay_s: float,
    label: str,
) -> Tuple[T | None, Exception | None]:
    """Call ``one_round(attempt)`` until it returns a result, doubling the delay from *base_delay_s*.

    Returns ``(result, None)``, or ``(None, last failure)`` once *max_attempts* rounds gave nothing.
    An exception the round raises itself is not retried and propagates unchanged.
    """
    attempts = iter(range(1, max_attempts + 1))
    failures: list[Exception | None] = []

    async def attempt() -> T:
        result, failure = await one_round(next(attempts))
        if result is None:
            failures.append(failure)
            raise _NoResult()
        return result

    policy = RetryPolicy(
        max_attempts=max_attempts,
        base_delay=base_delay_s,
        max_delay=math.inf,
        backoff_multiplier=2.0,
        jitter=False,
        strategy=RetryStrategy.EXPONENTIAL_BACKOFF,
        retryable_exceptions=(_NoResult,),
        non_retryable_exceptions=(),
    )
    try:
        return await RetryMechanism(policy).execute_async(attempt, operation_name=label), None
    except RetryExhaustedError:
        if len(failures) < max_attempts:  # raised by the round itself, not by this loop
            raise
        return None, failures[-1]
