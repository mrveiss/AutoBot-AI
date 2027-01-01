# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What is taken out of a stream of lines before a line is looked at on its own (#24415).

Redaction sees one line at a time. A private key spans many, and a cut through a very long line could part a
secret from the name that marks it, so both are handled here, on the stream.
"""

from __future__ import annotations

from autobot_shared.key_material import armour_markers, ends_inside_key
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER

MAX_LINE_BYTES = 65536
CUT_MARKER = " [the rest of an over-long line is not forwarded]"
MARKER_OVERLAP = 80  # longer than any BEGIN or END marker
_MAX_KEY_LINES = 200  # a block whose END never comes hides no more than this
_BEGIN, _END = armour_markers()


def cut_line(line: bytes) -> tuple[bytes, bytes]:
    """(what may be sent, the rest) of one line; the cut falls on a space, so no word is sent half."""
    if len(line) <= MAX_LINE_BYTES:
        return line, b""
    end = max(line.rfind(b" ", 0, MAX_LINE_BYTES), 0)
    return line[:end], line[end:]


class PrivateKeyMask:
    """Replaces everything from a private key's BEGIN to its END, across lines."""

    def __init__(self, inside: bool = False):
        self._left = _MAX_KEY_LINES if inside else 0
        self._carry = ""  # the end of the last piece skimmed

    def skim(self, piece: str) -> None:
        """Follow the markers through a part of a line that is not sent, even one cut in two."""
        seen = self._carry + piece
        if ends_inside_key(seen):
            self._left = _MAX_KEY_LINES
        elif _END.search(seen):
            self._left = 0
        self._carry = seen[-MARKER_OVERLAP:]

    def end_line(self) -> None:
        self._carry = ""

    def mask(self, line: str) -> str:
        """What of ``line`` may be sent; empty when nothing."""
        out = []
        while line:
            if self._left:
                end = _END.search(line)
                if end is None:
                    self._left -= 1
                    break
                self._left, line = 0, line[end.end() :]
                continue
            begin = _BEGIN.search(line)
            if begin is None:
                out.append(line)
                break
            out.append(line[: begin.start()] + REDACTED_PLACEHOLDER)
            self._left, line = _MAX_KEY_LINES, line[begin.end() :]
        return "".join(out).strip()
