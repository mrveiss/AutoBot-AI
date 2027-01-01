# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The plugin capability audit log as ``GET /plugins/audit`` answers it (Issue #9049, #18809)."""

from typing import List, Mapping

from pydantic import BaseModel

from autobot_shared.redis_utils import decode_redis_value


def _audit_field(data: Mapping, name: str, default: str = "") -> str:
    """Read one field from a ``plugin:capability:audit`` stream entry (#13274).

    The shared client is ``decode_responses=True``, so ``xrevrange`` yields ``str`` field names and a ``bytes``
    literal never matches; ``decode_redis_value`` keeps a non-decoding client working.
    """
    value = decode_redis_value(data.get(name))
    return default if value is None else value


class CapabilityAuditEntry(BaseModel):
    """Single capability audit log entry.

    Issue #9049.
    """

    timestamp: str
    plugin_name: str
    capability: str
    granted: bool
    operation: str
    metadata: str

    @classmethod
    def from_stream(cls, data: Mapping) -> "CapabilityAuditEntry":
        """The entry one ``xrevrange`` mapping holds."""
        return cls(
            timestamp=_audit_field(data, "timestamp"),
            plugin_name=_audit_field(data, "plugin_name"),
            capability=_audit_field(data, "capability"),
            # the writer stores str(granted), "True" or "False": casefold before comparing (#13274)
            granted=_audit_field(data, "granted", "false").lower() == "true",
            operation=_audit_field(data, "operation"),
            metadata=_audit_field(data, "metadata"),
        )


class CapabilityAuditLogResponse(BaseModel):
    """GET /plugins/audit response: the entries plus how many were returned (#18809)."""

    entries: List[CapabilityAuditEntry]
    total: int
