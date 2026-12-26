# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether this deployment has Redis switched off, as distinct from unreachable (#23730)."""

from __future__ import annotations

from autobot_shared.ssot_config import config


def redis_disabled() -> bool:
    """True only when configuration switches Redis off; an unreachable or failing server is not "disabled".

    Two flags say so: the connection manager's own, and ``AUTOBOT_REDIS_ENABLED``, which the manager does
    not read today.
    """
    from autobot_shared.redis_client import _get_connection_manager

    return not (config.redis.enabled and _get_connection_manager()._config.get("enabled", True))
