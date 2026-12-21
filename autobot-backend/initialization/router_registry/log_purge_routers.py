# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Log Purge Router Loader

Admin routers that PROPOSE purging secrets that reached the backend's own log files; nothing is rewritten until a
person approves in the Approvals inbox (#23456, #17038). Its own module so the core registry stays under its file
ceiling.
"""

from .loader import load_router_group

# (module_path, prefix, tags, name). The router carries its own ``/admin/...`` prefix, hence the empty one here.
LOG_PURGE_ROUTER_CONFIGS = [
    ("api.admin_log_env_override_purge", "", ["admin", "log-purge"], "admin_log_env_override_purge"),  # #23456
]


def load_log_purge_routers():
    """Load the log-purge proposal routers through the shared loader (outcome recorded, short count escalated).

    Returns:
        list: List of tuples in format (router, prefix, tags, name)
              Only includes routers that successfully imported.
    """
    return load_router_group("log_purge", LOG_PURGE_ROUTER_CONFIGS)
