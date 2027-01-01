# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One log line on its way out: redacted when it is made, and its wire formats (#24415)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from autobot_shared.secret_redaction import redact_content, redact_nested, redact_text
from autobot_shared.time_utils import parse_utc_iso
from services.log_forwarding.destination_config import normalize_level

_SYSLOG_SEVERITY = {"Debug": 7, "Information": 6, "Warning": 4, "Error": 3, "Fatal": 2}
_SYSLOG_USER_FACILITY = 1


@dataclass
class ForwardedEntry:
    """Structured log entry."""

    timestamp: str
    level: str
    message: str
    source: str
    properties: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def build(cls, message: str, level: str, source: str, properties: Optional[Dict[str, Any]]) -> "ForwardedEntry":
        """The entry for one line, with credentials masked before any destination sees it."""
        return cls(
            timestamp=datetime.now(timezone.utc).isoformat(),
            level=normalize_level(level),
            message=redact_content(redact_text(str(message))),
            source=source,
            properties=redact_nested(dict(properties or {}), extra_scan=redact_text),
        )

    def to_seq_format(self) -> Dict[str, Any]:
        """Convert to Seq CLEF format."""
        return {
            "@t": self.timestamp,
            "@l": self.level,
            "@mt": self.message,
            "Source": self.source,
            **self.properties,
        }

    def to_elasticsearch_format(self) -> Dict[str, Any]:
        """Convert to Elasticsearch format."""
        return {
            "@timestamp": self.timestamp,
            "level": self.level,
            "message": self.message,
            "source": self.source,
            "fields": self.properties,
        }

    def loki_timestamp(self) -> str:
        """Nanoseconds since the epoch, as Loki takes them."""
        return str(int(parse_utc_iso(self.timestamp).timestamp() * 1e9))

    def to_syslog_format(self) -> str:
        """Convert to syslog format."""
        priority = _SYSLOG_USER_FACILITY * 8 + _SYSLOG_SEVERITY.get(self.level, 6)
        line = f"<{priority}>{self.timestamp} {self.source}: {self.message}"
        return " ".join(line.splitlines())  # a newline would start a second record
