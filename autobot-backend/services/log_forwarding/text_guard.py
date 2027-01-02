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
#: Follows the placeholder where a key block stays open, so that a reader knows why lines are missing.
KEY_OPEN_MARKER = " [a private key block: nothing more of this stream is forwarded until its END line]"
_BEGIN, _END = armour_markers()


def cut_line(line: bytes) -> tuple[bytes, bytes]:
    """(what may be sent, the rest) of one line; the cut falls on a space, so no word is sent half."""
    if len(line) <= MAX_LINE_BYTES:
        return line, b""
    end = max(line.rfind(b" ", 0, MAX_LINE_BYTES), 0)
    return line[:end], line[end:]


class PrivateKeyMask:
    """Replaces everything from a private key's BEGIN to its END, across lines.

    A block stays masked until its END line, however long that takes; only the end of the stream ends it otherwise.
    """

    def __init__(self, inside: bool = False):
        self._inside = inside
        self._carry = ""  # the end of the last piece skimmed

    def skim(self, piece: str) -> None:
        """Follow the markers through a part of a line that is not sent, even one cut in two."""
        seen = self._carry + piece
        if ends_inside_key(seen):
            self._inside = True
        elif _END.search(seen):
            self._inside = False
        self._carry = seen[-MARKER_OVERLAP:]

    def end_line(self) -> None:
        self._carry = ""

    def mask(self, line: str) -> str:
        """What of ``line`` may be sent; empty when nothing."""
        out = []
        while line:
            if self._inside:
                end = _END.search(line)
                if end is None:
                    break
                self._inside, line = False, line[end.end() :]
                continue
            begin = _BEGIN.search(line)
            if begin is None:
                out.append(line)
                break
            out.append(line[: begin.start()] + REDACTED_PLACEHOLDER)
            self._inside, line = True, line[begin.end() :]
            if not _END.search(line):
                out.append(KEY_OPEN_MARKER)
        return "".join(out).strip()
