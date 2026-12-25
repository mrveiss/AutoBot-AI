# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the structured-log viewer (Seq or compatible) answers, for the tools that talk to it (#23856).

Read when asked, from the environment and then the project's ``.env``: the tools run by hand, where nothing
has loaded that file.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from autobot_shared.env_registry import REGISTRY
from autobot_shared.paths import project_root


class LogViewerSettings(BaseSettings):
    """The log viewer's address; the registry entry holds the one default."""

    model_config = SettingsConfigDict(
        env_file=str(project_root() / ".env"), env_file_encoding="utf-8", env_ignore_empty=True, extra="ignore"
    )

    url: str = Field(default=REGISTRY["AUTOBOT_LOG_VIEWER_URL"].default, alias="AUTOBOT_LOG_VIEWER_URL")


def log_viewer_url() -> str:
    """The log viewer's base URL, without a trailing slash."""
    return LogViewerSettings().url.rstrip("/")
