# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How a message is read when looking for a slash command in it (#24482)."""

from __future__ import annotations

#: Characters that may stand at a message's edge without being seen: they do not hide a command.
_EDGE = "".join(c for c in map(chr, range(0x3001)) if c.isspace()) + "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff"


def command_text(message: str) -> str:
    """*message* as commands are read in it: without the unseen characters at its edges."""
    return message.strip(_EDGE)
