# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What every log destination does: send, check, and say how it went (#24415)."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from autobot_shared.http_egress_guard import EgressBlockedError
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from services.log_forwarding.destination_config import DestinationConfig
from services.log_forwarding.entry import ForwardedEntry

logger = get_logger(__name__)

_EGRESS_REFUSED = (
    "refused by the egress policy: a private network address needs AUTOBOT_CONNECTOR_PRIVATE_NETWORK_EGRESS=true, "
    "and loopback and link-local addresses are not allowed over HTTP"
)


class DeliveryError(Exception):
    """A failure whose text is written here, so it may be shown and logged."""


class PartlyRejected(DeliveryError):
    """The destination took some entries and refused ``rejected`` of them: none is to be sent again."""

    def __init__(self, text: str, rejected: int):
        super().__init__(text)
        self.rejected = rejected


class LogDestination(ABC):
    """Abstract base class for log destinations."""

    def __init__(self, config: DestinationConfig):
        self.config = config
        self._healthy: Optional[bool] = None  # unknown until the first send or test
        self._last_error: Optional[str] = None
        self._checked_at: Optional[float] = None
        self._sent_count = 0
        self._failed_count = 0

    @abstractmethod
    async def _deliver(self, entries: List[ForwardedEntry]) -> None:
        """Send ``entries``; raise when they did not arrive."""

    @abstractmethod
    async def _probe(self) -> None:
        """Ask the destination whether it is there; raise when it is not."""

    def _refuse_unusable(self) -> None:
        if problem := self.config.problem:
            raise DeliveryError(problem)

    async def send(self, entries: List[ForwardedEntry]) -> bool:
        """Send log entries to destination; False when all of them may be sent again."""
        try:
            self._refuse_unusable()
            await self._deliver(entries)
        except PartlyRejected as exc:
            self._sent_count += len(entries) - exc.rejected
            self.record_failed(exc.rejected)
            self._note_failure(exc)
            return True
        except Exception as exc:
            self._note_failure(exc)
            return False
        self._sent_count += len(entries)
        if self._healthy is False:
            logger.info("Log destination %s takes lines again", self.config.name)
        self._healthy, self._last_error, self._checked_at = True, None, time.time()
        return True

    async def health_check(self) -> bool:
        """Check if destination is healthy."""
        try:
            self._refuse_unusable()
            await self._probe()
        except Exception as exc:
            self._note_failure(exc)
            return False
        self._healthy, self._last_error, self._checked_at = True, None, time.time()
        return True

    def record_failed(self, count: int) -> None:
        """Count lines given up on, after every retry."""
        self._failed_count += count

    def _note_failure(self, exc: Exception) -> None:
        """Keep a description without the address or the exception's own text, which can hold a credential."""
        if isinstance(exc, DeliveryError):
            text = str(exc)
        elif isinstance(exc, EgressBlockedError):
            text = _EGRESS_REFUSED
        else:
            text = describe_failure(exc)
        self._last_error = text
        if self._healthy is not False:  # once per outage: this line is forwarded too
            logger.warning("Log destination %s failed: %s", self.config.name, text)
        self._healthy, self._checked_at = False, time.time()

    @property
    def health(self) -> Dict[str, Any]:
        """What the last send or test showed, and when."""
        return {"healthy": self.is_healthy, "last_error": self._last_error, "checked_at": self._checked_at}

    @property
    def is_healthy(self) -> bool:
        """True once a send or a test succeeded and nothing failed since."""
        return self._healthy is True

    @property
    def stats(self) -> Dict[str, Any]:
        return {
            "name": self.config.name,
            "type": self.config.type.value,
            "healthy": self.is_healthy,
            "last_error": self._last_error,
            "sent_count": self._sent_count,
            "failed_count": self._failed_count,
        }
