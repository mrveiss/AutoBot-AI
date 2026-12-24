# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one parser of a Google service-account JSON held in the vault (#23464, #23409).

Vertex AI and Google Speech both store the service-account JSON text itself under their vault names. Both
need the same test of "is this really one": a path, malformed JSON or a JSON value of another type is not, and the
caller then reports itself unconfigured rather than handing the SDK something it cannot use. Stdlib only, so the
speech provider can import it without pulling in the vault's database layer.
"""

from __future__ import annotations

import json
from typing import Optional


def service_account_info(raw: Optional[str]) -> Optional[dict]:
    """The parsed service-account JSON object in *raw*, or None when it is not one (a path, bad JSON, wrong type)."""
    try:
        info = json.loads(raw or "")
    except ValueError:
        return None
    return info if isinstance(info, dict) and info.get("type") == "service_account" else None
