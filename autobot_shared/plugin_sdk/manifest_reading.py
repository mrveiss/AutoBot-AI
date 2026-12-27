# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The plain reason a ``plugin.json`` is refused (#23843): no path and no raw exception text in it."""

from __future__ import annotations

import json
from typing import Any, Dict

from pydantic import ValidationError

from .base import BASE_PACKAGE, is_package_name


def _why(error: Exception) -> str:
    if isinstance(error, json.JSONDecodeError):
        return "has a plugin.json that is not valid JSON"
    if not isinstance(error, ValidationError):
        return "has a plugin.json that could not be read"
    parts = []
    for item in error.errors():
        field = ".".join(str(part) for part in item["loc"])[:80]
        # A rule about two fields has no location; its message is the SDK's own text, never the file's.
        parts.append(f"'{field}' is not valid" if field else str(item.get("ctx", {}).get("error", "not valid")))
    return f"has an invalid plugin.json: {'; '.join(parts)}"


def refusal_entry(data: Any, directory_name: str, error: Exception) -> Dict[str, str]:
    """``{name: reason}`` for a manifest that failed; empty for one that is another subsystem's ``kind``."""
    declared = data if isinstance(data, dict) else {}
    if declared.get("kind", "plugin") != "plugin":
        return {}
    name = declared.get("name")
    if not (isinstance(name, str) and is_package_name(name) and name != BASE_PACKAGE):
        name = directory_name
    return {name: _why(error)}
