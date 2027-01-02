# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What is taken out of a stream of lines before a line is looked at on its own (#24415).

Redaction sees one line at a time. A private key spans many, and a cut through a very long line could part a
secret from the name that marks it, so both are handled here, on the stream.
"""

from __future__ import annotations

import re

from autobot_shared.key_material import armour_markers, ends_inside_key
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER

MAX_LINE_BYTES = 65536
CUT_MARKER = " [the rest of an over-long line is not forwarded]"
MARKER_OVERLAP = 80  # longer than any BEGIN or END marker
#: Follows the placeholder where a key block opens, so that a reader knows why lines may be missing.
KEY_OPEN_MARKER = " [a private key block: masked as long as its lines look like one]"
_BEGIN, _END = armour_markers()

#: A run of base64 this long is a key's full line (written 64, 70 or 76 wide), whatever stands around it.
_FULL_RUN = re.compile(r"[A-Za-z0-9+/]{40,}")
#: What parts a log line's prefix and wrapping from what it says, a line break written as ``\n`` included.
_BETWEEN = re.compile(r"""(?:\\+[rnt]|[\s"',:;{}\[\]()<>|])+""")
#: The last, shorter line of a key: whole groups of four, padded or not.
_SHORT_END = re.compile(r"(?:[A-Za-z0-9+/]{4}){0,18}(?:[A-Za-z0-9+/]{4}|[A-Za-z0-9+/]{3}=|[A-Za-z0-9+/]{2}==)")
_CHECKSUM = re.compile(r"=[A-Za-z0-9+/]{4}")  # PGP's, after the body
_HEADER = re.compile(r"(?:Proc-Type|DEK-Info|Version|Comment|Charset|MessageID|Hash): \S")
#: A line that is only a log's prefix: how a logger writes the empty line after a key's headers.
_PREFIX_ONLY = re.compile(r"(?:[-|:\]>]|\b(?:DEBUG|INFO|WARNING|ERROR))$")


def _is_short_end(token: str) -> bool:
    """Whether ``token`` reads as the end of a key and not as a word such as "done"."""
    word = token.isalpha() and (token.islower() or token.isupper() or token.istitle())
    return not word and _SHORT_END.fullmatch(token) is not None


def cut_line(line: bytes) -> tuple[bytes, bytes]:
    """(what may be sent, the rest) of one line; the cut falls on a space, so no word is sent half."""
    if len(line) <= MAX_LINE_BYTES:
        return line, b""
    end = max(line.rfind(b" ", 0, MAX_LINE_BYTES), 0)
    return line[:end], line[end:]


class PrivateKeyMask:
    """Replaces a private key, from its BEGIN line on, as long as the lines look like one.

    The block ends at its END line, or before the first line that is none of: an armour header (directly after
    BEGIN), an empty line, a line with a full run of base64, the one shorter line after such a line, a checksum.
    """

    def __init__(self):
        self._block = ""  # "" outside; else what came last: "head" (BEGIN, headers), "full" or "end" of the body
        self._carry = ""  # the end of the last piece skimmed

    def skim(self, piece: str) -> None:
        """Follow the markers through a part of a line that is not sent, even one cut in two."""
        seen = self._carry + piece
        if ends_inside_key(seen):
            self._block = "head"
        elif _END.search(seen):
            self._block = ""
        self._carry = seen[-MARKER_OVERLAP:]

    def end_line(self) -> None:
        self._carry = ""

    def _continues(self, line: str) -> bool:
        """Whether ``line``, inside a block, still looks like part of it."""
        text = line.replace("\\/", "/")  # as JSON may write a slash
        if _FULL_RUN.search(text):
            self._block = "full"
            return True
        last = next((token for token in reversed(_BETWEEN.split(text)) if token), "")
        if _CHECKSUM.fullmatch(last) or (self._block == "full" and _is_short_end(last)):
            self._block = "end"
            return True
        if self._block != "head":
            return False
        return bool(_HEADER.search(line) or _PREFIX_ONLY.search(line))

    def mask(self, line: str) -> str:
        """What of ``line`` may be sent; empty when nothing."""
        out = []
        while line:
            if self._block:
                if end := _END.search(line):
                    self._block, line = "", line[end.end() :]
                elif self._continues(line):
                    break
                else:
                    self._block = ""
                continue
            begin = _BEGIN.search(line)
            if begin is None:
                out.append(line)
                break
            out.append(line[: begin.start()] + REDACTED_PLACEHOLDER)
            self._block = "head"
            line = line[begin.end() :]
            if not _END.search(line):
                out.append(KEY_OPEN_MARKER)
                break
        return "".join(out).strip()
