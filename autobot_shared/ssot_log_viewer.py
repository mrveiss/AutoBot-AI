# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the structured-log viewer (Seq or compatible) answers, for the tools that talk to it (#23856).

Read when asked, from the environment and then the project's ``.env``: the tools run by hand, where nothing
has loaded that file.
"""

from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from autobot_shared.env_registry import REGISTRY
from autobot_shared.slm_credential_actions import is_loopback_host
from autobot_shared.ssot_paths import ssot_env_file


class LogViewerSettings(BaseSettings):
    """The log viewer's address; the registry entry holds the one default."""

    model_config = SettingsConfigDict(
        env_file=ssot_env_file(), env_file_encoding="utf-8", env_ignore_empty=True, extra="ignore"
    )

    url: str = Field(default=REGISTRY["AUTOBOT_LOG_VIEWER_URL"].default, alias="AUTOBOT_LOG_VIEWER_URL")


def log_viewer_url() -> str:
    """The log viewer's base URL, without a trailing slash."""
    return LogViewerSettings().url.rstrip("/")


def log_viewer_url_for_credentials(url: str | None = None) -> str:
    """``url`` or the setting, for a tool that sends a password or key there.

    Raises ``ValueError`` for an address that is neither HTTPS nor on this machine: the credential would cross
    the network in clear text.
    """
    url = (url or log_viewer_url()).rstrip("/")
    parts = urlsplit(url)
    if parts.scheme == "https" or (parts.scheme == "http" and is_loopback_host(parts.hostname or "")):
        return url
    raise ValueError(
        f"No credentials are sent to {parts.scheme}://{parts.hostname}: use https, or run this on its host"
    )
