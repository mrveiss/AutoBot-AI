# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bookkeeping for plugin entry points whose file already executed once (#22946)."""

from typing import Dict

#: Entry points whose file was executed once and failed. The first failure is final: nothing executes that
#: file again in this process (#22946), the same rule ``llm_shared.torch_loader`` applies to heavy imports.
_FAILED_FILE_LOADS: Dict[str, Exception] = {}


def _entry_module_missing(exc: ModuleNotFoundError, entry_point: str) -> bool:
    """True when the entry module (or a parent package of it) is what was not found, so no file ran."""
    name = exc.name or ""
    return bool(name) and (entry_point == name or entry_point.startswith(name + "."))
