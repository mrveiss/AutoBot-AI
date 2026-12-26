# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Blue-green deployment defaults, shared by the ORM columns and the request schema (#23540)."""

DEFAULT_HEALTH_CHECK_INTERVAL = 10
DEFAULT_HEALTH_CHECK_TIMEOUT = 300
DEFAULT_POST_DEPLOY_MONITOR_DURATION = 1800  # seconds of health monitoring after the switch
DEFAULT_HEALTH_FAILURE_THRESHOLD = 3  # consecutive health failures before rollback
