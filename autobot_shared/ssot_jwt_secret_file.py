# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``AUTOBOT_JWT_SECRET_FILE``: the backend's JWT signing secret, read from a mounted file (#19368).

``ssot_config.py`` is over the file-size ceiling and may not grow, so the field and its reader live here and
``MiscConfig`` inherits them via ``MiscSplitSettings``. ``config.misc.jwt_secret`` stays the one definition every
consumer reads; when the file is set it wins over ``AUTOBOT_JWT_SECRET``. The backend signs service JWTs with
that value and the SLM verifies with ``SLM_JWT_SECRET_FILE``: the hardened overlay points both at one secret.
"""

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from autobot_shared.paths import project_root
from autobot_shared.secret_file import read_secret_file


class JwtSecretFileSettings(BaseSettings):
    """Mixin: the host class MUST declare a ``jwt_secret`` field (``MiscConfig`` does); the validator assigns it."""

    model_config = SettingsConfigDict(env_file=str(project_root() / ".env"), env_file_encoding="utf-8", extra="ignore")

    jwt_secret_file: str = Field(default="", alias="AUTOBOT_JWT_SECRET_FILE")

    @model_validator(mode="after")
    def _apply_jwt_secret_file(self) -> "JwtSecretFileSettings":
        """Set but unreadable or empty raises ``SecretFileError``: no fallback to a weaker secret."""
        if self.jwt_secret_file:
            secret = read_secret_file("AUTOBOT_JWT_SECRET_FILE", self.jwt_secret_file)
            setattr(self, "jwt_secret", secret)  # the field MiscConfig defines  # noqa: B010
        return self
