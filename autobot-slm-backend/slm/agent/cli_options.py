# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Command-line options of the SLM node agent, their defaults, and its log format.

Moved out of ``agent.py`` (#15555), which keeps the agent itself.
"""

import argparse
import logging
import os

from autobot_shared import env_utils
from autobot_shared.fleet_constants import DEFAULT_HEARTBEAT_INTERVAL
from autobot_shared.service_url import service_url

# Local notification server port (for git hooks)
DEFAULT_NOTIFY_PORT = env_utils.env_int("SLM_NOTIFY_PORT", 8000)

# Standalone agent defaults - agent runs on remote VMs, not AutoBot main host
# These are configured via CLI args or environment variables at deployment
# Issue #694: Use environment variable with fallback
# Issue #768: Use SSOT config when available, fall back to env var


def _get_default_admin_url() -> str:
    """Get default admin URL from env or SSOT config."""
    env_url = os.getenv("SLM_ADMIN_URL")
    if env_url:
        return env_url
    try:
        from autobot_shared.ssot_config import get_config

        return get_config().slm_url
    except Exception:
        # Fallback for standalone deployments without full AutoBot.
        # Use 127.0.0.1 rather than a hardcoded fleet IP so the agent fails
        # clearly on a misconfigured node instead of routing to the wrong host
        # (#2747).  Set SLM_ADMIN_URL or SLM_HOST env vars to override.
        slm_host = os.getenv("SLM_HOST", "127.0.0.1")  # noqa: ssot-fallback
        return service_url(slm_host, 8000)


DEFAULT_ADMIN_URL = _get_default_admin_url()


def parse_agent_options() -> argparse.Namespace:
    """
    Parse command-line arguments.

    Related to Issue #726.
    """
    parser = argparse.ArgumentParser(description="SLM Node Agent")
    parser.add_argument(
        "--admin-url",
        default=os.environ.get("SLM_ADMIN_URL", DEFAULT_ADMIN_URL),
        help="Admin machine URL",
    )
    parser.add_argument(
        "--node-id",
        default=os.environ.get("SLM_NODE_ID"),
        help="Node ID",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=DEFAULT_HEARTBEAT_INTERVAL,
        help="Heartbeat interval in seconds",
    )
    parser.add_argument(
        "--services",
        nargs="*",
        default=[],
        help="Systemd services to monitor",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    parser.add_argument(
        "--code-source",
        action="store_true",
        default=env_utils.env_flag("SLM_CODE_SOURCE"),
        help="Enable code-source mode (starts notify server for git hooks)",
    )
    parser.add_argument(
        "--notify-port",
        type=int,
        default=int(os.environ.get("SLM_NOTIFY_PORT", str(DEFAULT_NOTIFY_PORT))),
        help="Port for notification server (code-source mode)",
    )
    return parser.parse_args()


def configure_agent_logging(debug: bool) -> None:
    """
    Configure logging based on debug flag.

    Related to Issue #726.
    """
    level = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
