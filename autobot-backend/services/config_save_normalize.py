# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Field-name normalisation a saved config applies before it is written (#594).

Split out of ``ConfigService.save_full_config`` unchanged, so that file stays under the
size ceiling while it gains the version check (#18493).
"""

from type_defs.common import Metadata

#: Frontend field name -> config.yaml field name.
_LOGGING_FIELD_MAPPING = {"level": "log_level", "file": "log_to_file"}


def normalize_logging_for_save(logging_cfg: Metadata) -> Metadata:
    """The ``logging`` section in config.yaml's field names; ``log_levels`` is generated at runtime, so dropped."""
    normalized: Metadata = {}
    for key, value in logging_cfg.items():
        if key == "log_levels":
            continue
        normalized[_LOGGING_FIELD_MAPPING.get(key, key)] = value
    return normalized
