# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Per-node retry settings of the graph runner, in the shared retry vocabulary (#17855)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Tuple, Type

from autobot_shared.retry_mechanism import RetryMechanism, RetryPolicy, RetryStrategy


class BackoffMode(str, Enum):
    """Back-off strategy for node retries."""

    FIXED = "fixed"
    LINEAR = "linear"
    EXPONENTIAL = "exponential"


_STRATEGIES = {
    BackoffMode.FIXED: RetryStrategy.FIXED_DELAY,
    BackoffMode.LINEAR: RetryStrategy.LINEAR_BACKOFF,
    BackoffMode.EXPONENTIAL: RetryStrategy.EXPONENTIAL_BACKOFF,
}


@dataclass
class NodeRetryConfig:
    """Per-node retry configuration.

    Attributes:
        max_retries: Maximum number of retry attempts (0 = no retry).
        backoff_mode: Delay growth strategy.
        base_delay_s: Base delay in seconds before the first retry.
        max_delay_s: Upper bound on retry delay (prevents unbounded waits).
        retryable_exceptions: Only retry on these exception types.
                              Empty tuple means retry on any ``Exception``.
    """

    max_retries: int = 0
    backoff_mode: BackoffMode = BackoffMode.FIXED
    base_delay_s: float = 1.0
    max_delay_s: float = 60.0
    retryable_exceptions: Tuple[Type[Exception], ...] = field(default_factory=tuple)

    def delay_for(self, attempt: int) -> float:
        """Return the delay (seconds) before *attempt* (1-indexed)."""
        if attempt <= 1:
            return 0.0
        policy = RetryPolicy(
            base_delay=self.base_delay_s,
            max_delay=self.max_delay_s,
            backoff_multiplier=2.0,
            jitter=False,
            strategy=self.strategy,
        )
        return RetryMechanism(policy).calculate_delay(attempt - 1)

    @property
    def strategy(self) -> RetryStrategy:
        """:attr:`backoff_mode` in the shared retry vocabulary."""
        return _STRATEGIES[self.backoff_mode]

    def is_retryable(self, exc: Exception) -> bool:
        """Return True when *exc* qualifies for a retry."""
        if not self.retryable_exceptions:
            return True
        return isinstance(exc, self.retryable_exceptions)
