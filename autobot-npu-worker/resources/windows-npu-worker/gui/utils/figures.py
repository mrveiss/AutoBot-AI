# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""How the windows show a figure of the worker, and one that the worker did not measure (#24126)"""

NOT_REPORTED = "not reported"


def figure_text(value: float | None, unit: str = "", digits: int = 1) -> str:
    """The figure with its unit, or that the worker reported none"""
    return NOT_REPORTED if value is None else f"{value:.{digits}f}{unit}"
