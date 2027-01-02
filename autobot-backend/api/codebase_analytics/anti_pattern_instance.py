# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one ``AntiPatternDetector`` of the codebase analytics scan (#22621).

The per-file analyzer and the cross-file pass ask here instead of constructing their own. The
instance is safe to share: both ``analyze_file`` and ``analyze_cross_file_only`` work on a copy
with an index of its own.
"""

import threading
from functools import lru_cache
from typing import Any

_construction_lock = threading.Lock()


@lru_cache(maxsize=1)
def _detector_of(detector_class: type) -> Any:
    return detector_class()


def codebase_anti_pattern_detector() -> Any:
    """The shared detector, constructed on first use. Raises what the import or the constructor raises."""
    from code_analysis.src.anti_pattern_detector import AntiPatternDetector

    with _construction_lock:
        return _detector_of(AntiPatternDetector)
