# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The path settings split out of ``ssot_config.PathConfig``, joined into one base (#22149).

``ssot_config.py`` is over the file-size ceiling and may not grow, so ``PathConfig`` inherits this one base.
"""

from pydantic import Field

from autobot_shared.ssot_ssh import SSHIdentitySettings


class PathSplitSettings(SSHIdentitySettings):
    """The ``config.path`` fields defined outside ``ssot_config.py``."""

    # Where the installer writes the service env files and keys; absolute, never relative to base_dir.
    system_config_dir: str = Field(default="/etc/autobot", alias="AUTOBOT_SYSTEM_CONFIG_DIR")
