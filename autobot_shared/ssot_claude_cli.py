# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where the ``claude`` CLI and its user-level config live; ``PathConfig`` inherits these fields.

Split out of ``ssot_config.py``, which is over the file-size ceiling and may not grow.
"""

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from autobot_shared.paths import project_root


class ClaudeCliSettings(BaseSettings):
    """The ``config.path`` fields for the Claude Code CLI."""

    model_config = SettingsConfigDict(env_file=str(project_root() / ".env"), env_file_encoding="utf-8", extra="ignore")

    # Override for the `claude` CLI binary (LLC claude_code adapter, GH#12478); empty =
    # PATH, then per-user install locations (set it when ~/.local/bin is off the service PATH).
    claude_cli_path: str = Field(default="", alias="AUTOBOT_CLAUDE_CLI_PATH")
    # Claude Code user-level config dir (agents/, skills/); empty = ~/.claude of the backend account.
    claude_config_dir: str = Field(
        default="", validation_alias=AliasChoices("AUTOBOT_CLAUDE_CONFIG_DIR", "CLAUDE_CONFIG_DIR")
    )
