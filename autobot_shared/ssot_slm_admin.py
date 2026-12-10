# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM admin's username, split out of ``ssot_config.MiscConfig`` (#22425).

``ssot_config.py`` is over the file-size ceiling and may not grow, so the field lives here and ``MiscConfig``
inherits it: ``config.misc.slm_admin_username`` is the single definition. It is the SLM's own admin
(``slm_users``), deliberately not ``auth.admin_username``, which names the backend's ``autobot_users`` admin.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from autobot_shared.paths import project_root
from autobot_shared.slm_admin_name import DEFAULT_SLM_ADMIN_USERNAME


class SlmAdminSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(project_root() / ".env"), env_file_encoding="utf-8", extra="ignore")

    slm_admin_username: str = Field(
        default=DEFAULT_SLM_ADMIN_USERNAME, alias="SLM_ADMIN_USERNAME"
    )  # == slm_admin_name.SLM_ADMIN_USERNAME_ENV; pydantic needs a literal


def slm_admin_username() -> str:
    """The SLM admin's username, read when called so an environment set after import still applies."""
    from autobot_shared.ssot_config import get_config  # noqa: PLC0415 -- ssot_config imports this module

    return get_config().misc.slm_admin_username
