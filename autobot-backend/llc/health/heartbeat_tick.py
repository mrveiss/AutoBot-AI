# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one Redis key the heartbeat scheduler's last poll is recorded under (#22824).

The scheduler writes it, the health probe reads it; both import the name from here
so a rename cannot leave one side reading a key nothing writes.
"""

LAST_TICK_KEY = "llc:heartbeat:last_tick"
