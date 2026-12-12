# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one ``print_step`` for AutoBot scripts (#22560, census #18132).

Defined once here; ``autobot-backend/utils/script_utils.py`` and the standalone
scripts under ``autobot-infrastructure/shared/scripts`` import it. Output is the
status symbol, a space, then the step text.
"""

_STATUS_SYMBOLS = {
    "info": "📋",
    "success": "✅",
    "warning": "⚠️",
    "error": "❌",
    "running": "🔄",
}


def print_step(step: str, status: str = "info"):
    """Print a step with a status symbol (info, success, warning, error, running)."""
    symbol = _STATUS_SYMBOLS.get(status, "📋")
    print(f"{symbol} {step}")  # noqa: print  # canonical: ignore py-print-smoke
