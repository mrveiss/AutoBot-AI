# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a fake Redis stores for a written value, refusing what the real client refuses (#22825)."""

from autobot_shared.redis_utils import decode_redis_value

try:
    from redis.exceptions import DataError
except ImportError:  # redis-py absent or stubbed
    DataError = TypeError


def redis_wire_value(value: object) -> str:
    """*value* as ``decode_responses=True`` would read it back; raises for ``None``, ``bool`` and objects."""
    if isinstance(value, bool) or not isinstance(value, (str, bytes, int, float)):
        raise DataError(f"Invalid input of type: {type(value).__name__!r}")
    return str(decode_redis_value(value))
