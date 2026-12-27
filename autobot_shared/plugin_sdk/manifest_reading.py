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

_MAX_ERRORS = 10  # in one answer
_MAX_FIELD_PATH = 80  # characters; a path can hold a key the manifest chose


def manifest_fault(error: Exception) -> str:
    """What is wrong with a manifest, for discovery and install alike: positions, field paths and rules.

    The manifest's validators have fixed messages, so no value the file holds is repeated.
    """
    if isinstance(error, json.JSONDecodeError):
        return f"plugin.json is not valid JSON (line {error.lineno}, column {error.colno})"
    if not isinstance(error, ValidationError):
        return "plugin.json could not be read as a manifest"
    errors = error.errors(include_url=False, include_input=False, include_context=False)[:_MAX_ERRORS]
    named = [(".".join(str(part) for part in e["loc"]) or "manifest", e["msg"]) for e in errors]
    return "Invalid plugin manifest: " + "; ".join(f"{path[:_MAX_FIELD_PATH]}: {msg}" for path, msg in named)


def refusal_entry(data: Any, directory_name: str, error: Exception) -> Dict[str, str]:
    """``{name: reason}`` for a manifest that failed; empty for one that is another subsystem's ``kind``."""
    declared = data if isinstance(data, dict) else {}
    if declared.get("kind", "plugin") != "plugin":
        return {}
    name = declared.get("name")
    if not (isinstance(name, str) and is_package_name(name) and name != BASE_PACKAGE):
        name = directory_name
    return {name: manifest_fault(error)}
