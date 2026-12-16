# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The overseer's step executor resolves a chat's workspace, which can start a lease heartbeat (#23221)."""

from testkit.workspace_registries import stop_workspace_beats  # noqa: F401 -- autouse: awaits a beat a test left
