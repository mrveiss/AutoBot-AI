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

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.ssot_constants import TTL_30_DAYS

ANTI_PATTERN_CACHE_KEY = "anti_pattern_analysis"
ANTI_PATTERN_CACHE_TTL = env_int_clamped("AUTOBOT_ANTI_PATTERN_CACHE_TTL", 3600, min_v=1, max_v=604800)
# A per-root report outlives the latest-scan key: debt calculation never triggers a scan, so a source
# that is not the install root must keep its anti-patterns as long as the debt store keeps its results.
ANTI_PATTERN_ROOT_REPORT_TTL = env_int_clamped(
    "AUTOBOT_ANTI_PATTERN_ROOT_REPORT_TTL", TTL_30_DAYS, min_v=1, max_v=TTL_30_DAYS * 12
)


def latest_report_key() -> str:
    """The key of the most recent scan of any root."""
    return f"{ANTI_PATTERN_CACHE_KEY}:latest"


def root_report_key(root_path: "str | Path") -> str:
    """The key of the most recent scan of exactly *root_path* (resolved, so ``.`` and its absolute form agree)."""
    digest = hashlib.sha256(str(Path(root_path).resolve()).encode("utf-8")).hexdigest()[:32]
    return f"{ANTI_PATTERN_CACHE_KEY}:root:{digest}"
