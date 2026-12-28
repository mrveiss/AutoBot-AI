# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The marker ``with_error_handling`` re-raises unchanged (#17982).

A module of its own, importing nothing, so code on the config and logging init path can subclass it
without loading the error-boundary package (#23738).
"""


class PassThroughError(Exception):
    """Marker base: ``with_error_handling`` re-raises these unchanged.

    A subclass is answered by an app-level exception handler (e.g. the
    registry-unavailable 503), which the decorator would otherwise pre-empt
    by converting the error into a generic trace-id 500 (#17982).
    """
