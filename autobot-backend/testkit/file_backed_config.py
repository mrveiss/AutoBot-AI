# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A ``config_manager`` stand-in that reads the real config.yaml back (#18482, #18493).

``ConfigService`` binds ``config_manager`` once, at import (see #13083/#13084), so a test redirects
it by patching ``services.config_service.config_manager``. This double exposes only what the
writers use, and reads the file on every call so a test sees exactly what a reader process would.
"""

from pathlib import Path
from typing import Any, Dict, Optional

import yaml


class FileBackedConfigManager:
    """Minimal ``config_manager``: ``base_config_file`` plus reads of whatever is on disk."""

    def __init__(self, base_config_file: Path, llm_config: Optional[Dict[str, Any]] = None):
        self.base_config_file = base_config_file
        self.llm_config = llm_config or {}

    def to_dict(self) -> Dict[str, Any]:
        if not self.base_config_file.exists():
            return {}
        return yaml.safe_load(self.base_config_file.read_text(encoding="utf-8")) or {}

    def get(self, path: str, default: Any = None) -> Any:
        return self.to_dict().get(path, default)

    def get_llm_config(self) -> Dict[str, Any]:
        return self.llm_config

    def reload(self) -> None:
        """Nothing is cached, so there is nothing to reload."""
