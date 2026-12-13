# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the pending-CAPTCHA status route reports about each waiting CAPTCHA (#22232).

Kept apart from ``captcha_human_loop``: it records the URL, type and expiry when a
CAPTCHA starts waiting, and renders the entries the API returns.
"""

from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, Mapping

from autobot_shared.time_utils import now_utc


class PendingCaptchaDetails:
    """URL, type and expiry of each CAPTCHA awaiting a human, by CAPTCHA id."""

    def __init__(self) -> None:
        self._details: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def deadline(timeout_seconds: float) -> datetime:
        """The UTC instant a wait of ``timeout_seconds`` starting now runs out."""
        return now_utc() + timedelta(seconds=timeout_seconds)

    def remaining_seconds(self, captcha_id: str, default: float) -> float:
        """Seconds until the registered deadline (0 once past); ``default`` when none is registered."""
        expires_at = self._details.get(captcha_id, {}).get("expires_at")
        return default if expires_at is None else max(0.0, (expires_at - now_utc()).total_seconds())

    def expires_at_iso(self, captcha_id: str) -> str | None:
        """The registered deadline as ISO-8601, or None when none is registered."""
        expires_at = self._details.get(captcha_id, {}).get("expires_at")
        return expires_at.isoformat() if expires_at else None

    def register(
        self, captcha_id: str, url: str, captcha_type: str, timeout_seconds: float, expires_at: datetime
    ) -> None:
        """Record a CAPTCHA that has just started waiting; ``expires_at`` is the deadline the wait uses."""
        self._details[captcha_id] = {
            "url": url,
            "captcha_type": captcha_type,
            "timeout_seconds": timeout_seconds,
            "expires_at": expires_at,
        }

    def discard(self, captcha_id: str) -> None:
        """Forget a CAPTCHA that is no longer waiting."""
        self._details.pop(captcha_id, None)

    def entries(self, captcha_ids: Iterable[str], results: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
        """Entries by id; ``results`` maps an id to its resolution status enum (pending when absent)."""
        return {captcha_id: self._entry(captcha_id, results.get(captcha_id)) for captcha_id in captcha_ids}

    def _entry(self, captcha_id: str, status: Any) -> Dict[str, Any]:
        detail = self._details.get(captcha_id, {})
        return {
            "status": status.value if status else "pending",
            "url": detail.get("url", ""),
            "captcha_type": detail.get("captcha_type", "unknown"),
            "timeout_seconds": detail.get("timeout_seconds", 0.0),
            "expires_at": self.expires_at_iso(captcha_id),
        }
