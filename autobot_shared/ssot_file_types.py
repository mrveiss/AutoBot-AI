# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The file type settings of ``config.misc`` (#23845), inherited through ``MiscSplitSettings``."""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from autobot_shared.ssot_paths import ssot_env_file


class FileTypeSettings(BaseSettings):
    """Which file types the administrator has turned off."""

    model_config = SettingsConfigDict(env_file=ssot_env_file(), env_file_encoding="utf-8", extra="ignore")

    #: Comma-separated type names, e.g. ``docx,xlsx``. A disabled type is refused everywhere it would be read.
    disabled_file_types: str = Field(default="", alias="AUTOBOT_DISABLED_FILE_TYPES")
