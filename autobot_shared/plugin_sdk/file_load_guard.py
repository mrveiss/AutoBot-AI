# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bookkeeping for plugin entry points whose file already executed once (#22946)."""

import sys
from types import ModuleType
from typing import Dict, Optional, cast

#: Entry points whose file was executed once and failed. The first failure is final: nothing executes that
#: file again in this process (#22946), the same rule ``llm_shared.torch_loader`` applies to heavy imports.
_FAILED_FILE_LOADS: Dict[str, Exception] = {}


def _entry_module_missing(exc: ModuleNotFoundError, entry_point: str) -> bool:
    """True when the entry module (or a parent package of it) is what was not found, so no file ran."""
    name = exc.name or ""
    return bool(name) and (entry_point == name or entry_point.startswith(name + "."))


def is_failed_file_load(entry_point: str) -> bool:
    """True when the entry point's file already failed once in this process, so only a worker restart retries it."""
    return entry_point in _FAILED_FILE_LOADS


def record_failed_file_load(entry_point: str, exc: Exception) -> None:
    """First failure is final: remember it and block later imports instead of re-running the file."""
    _FAILED_FILE_LOADS[entry_point] = exc
    cast(Dict[str, Optional[ModuleType]], sys.modules)[entry_point] = None
