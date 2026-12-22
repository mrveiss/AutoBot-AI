# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The Redis keys the anti-pattern detector publishes its report under (#22359).

``<prefix>:latest`` holds whichever scan ran last, for any root. A reader that needs
ONE project's report (technical debt) must not read it: it may be another project's
scan. ``<prefix>:root:<digest>`` is written by every scan under a digest of the scanned
root, so a reader that knows the root reads exactly that project's report.
"""

import hashlib
from pathlib import Path

ANTI_PATTERN_CACHE_KEY = "anti_pattern_analysis"


def latest_report_key() -> str:
    """The key of the most recent scan of any root."""
    return f"{ANTI_PATTERN_CACHE_KEY}:latest"


def root_report_key(root_path: "str | Path") -> str:
    """The key of the most recent scan of exactly *root_path* (resolved, so ``.`` and its absolute form agree)."""
    digest = hashlib.sha256(str(Path(root_path).resolve()).encode("utf-8")).hexdigest()[:32]
    return f"{ANTI_PATTERN_CACHE_KEY}:root:{digest}"
