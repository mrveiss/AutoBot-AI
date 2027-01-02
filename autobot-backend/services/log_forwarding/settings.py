# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The tunables of log forwarding, read from the env registry (#24415)."""

from autobot_shared.env_utils import env_registered

#: Most lines held for one destination; past it the newest are dropped and counted.
QUEUE_SIZE: int = env_registered("AUTOBOT_LOG_FORWARDING_QUEUE_SIZE")
#: Seconds one connect, send or health check may take, and the longest ``stop`` waits for what is queued.
SEND_TIMEOUT_S: float = env_registered("AUTOBOT_LOG_FORWARDING_SEND_TIMEOUT_S", positive_finite=True)
