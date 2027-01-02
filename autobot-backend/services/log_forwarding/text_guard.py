# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What is taken out of a stream of lines before a line is looked at on its own (#24415).

Redaction sees one line at a time. A private key spans many, and a cut through a very long line could part a
secret from the name that marks it, so both are handled here, on the stream.
"""

from __future__ import annotations

import json
import re

from autobot_shared.key_material import armour_markers, ends_inside_key
from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER
from services.log_forwarding.destination_config import read_log_prefix

MAX_LINE_BYTES = 65536
CUT_MARKER = " [the rest of an over-long line is not forwarded]"
MARKER_OVERLAP = 80  # longer than any BEGIN or END marker
#: Follows the placeholder where a key block opens, so that a reader knows why lines may be missing.
KEY_OPEN_MARKER = " [a private key block: masked as long as its lines look like one]"
_BEGIN, _END = armour_markers()

#: A run of base64 this long is a key's full line (written 64, 70 or 76 wide), whatever stands around it.
_FULL_RUN = re.compile(r"[A-Za-z0-9+/]{40,}")
#: What parts a log line's prefix and wrapping from what it says, a line break written as ``\n`` included.
_BETWEEN = re.compile(r"""(?:\\{1,8}[rnt]|[\s"',:;{}\[\]()<>|])+""")
#: The last, shorter line of a key: whole groups of four, padded or not.
_SHORT_END = re.compile(r"(?:[A-Za-z0-9+/]{4}){0,18}(?:[A-Za-z0-9+/]{4}|[A-Za-z0-9+/]{3}=|[A-Za-z0-9+/]{2}==)")
_CHECKSUM = re.compile(r"=[A-Za-z0-9+/]{4}")  # PGP's, after the body
_HEADER = re.compile(r"(?:Proc-Type|DEK-Info|Version|Comment|Charset|MessageID|Hash): \S")
#: A line that is only a log's prefix: how a logger writes the empty line after a key's headers.
_PREFIX_ONLY = re.compile(r"(?:[-|:\]>]|\b(?:DEBUG|INFO|WARNING|ERROR))$")


#: For this many lines after an ordinary line ended a block, a line that ends in key material is masked.
_WATCHED_LINES = 200
_WHOLE_RUN = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")


def _last_word(line: str) -> str:
    """The last word of what ``line`` says, whatever log prefix it has; of a JSON record, of its message."""
    return (_said(line).rsplit(None, 1) or [""])[-1]


def _said(line: str) -> str:
    """What ``line`` says once its log prefix, and a JSON record around the message, are taken off."""
    text = read_log_prefix(line)[1]
    if text.startswith("{"):
        try:
            record = json.loads(text)
        except (ValueError, RecursionError):
            return text
        values = (record.get(key) for key in ("message", "msg", "log"))
        message = next((value for value in values if isinstance(value, str)), None)
        return text if message is None else read_log_prefix(message.strip())[1]
    return text.replace("\\/", "/")


def _is_full_line(word: str) -> bool:
    """Whether ``word`` is one long run of base64, mixed as a key's is.

    A hash has no capitals or no small letters, and a path seldom has all three kinds.
    """
    mixed = any(map(str.isupper, word)) and any(map(str.islower, word)) and any(map(str.isdigit, word))
    return mixed and _WHOLE_RUN.fullmatch(word) is not None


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
    The block is not forgotten there: for a while, lines that end in key material stay masked.
    """

    def __init__(self):
        self._block = ""  # "" outside; else what came last: "head" (BEGIN, headers), "full" or "end" of the body
        self._carry = ""  # the end of the last piece skimmed
        self._watched = 0  # lines still looked at after an ordinary line ended a block
        self._after_full = False  # the last of them was a full key line

    def skim(self, piece: str) -> None:
        """Follow the markers through a part of a line that is not sent, even one cut in two."""
        seen = self._carry + piece
        if ends_inside_key(seen):
            self._block, self._watched = "head", 0
        elif _END.search(seen):
            self._block, self._watched = "", 0
        self._carry = seen[-MARKER_OVERLAP:]

    def end_line(self) -> None:
        self._carry = ""

    def _continues(self, line: str) -> bool:
        """Whether ``line``, inside a block, still looks like part of it."""
        text = line.replace("\\/", "/")  # as JSON may write a slash
        if _FULL_RUN.search(text):
            self._block = "full"
            return True
        ending = text.rstrip(" \t\"',:;{}[]()<>|")[-200:]  # the last token only, however long the line
        last = next((token for token in reversed(_BETWEEN.split(ending)) if token), "")
        if _CHECKSUM.fullmatch(last) or (self._block == "full" and _is_short_end(last)):
            self._block = "end"
            return True
        if self._block != "head":
            return False
        return bool(_HEADER.search(line) or _PREFIX_ONLY.search(line))

    def _watch(self, line: str) -> str:
        """One of the lines after an interrupted block: what of it is still to be looked at."""
        self._watched -= 1
        after_full, self._after_full = self._after_full, False
        end, begin = _END.search(line), _BEGIN.search(line)
        if begin and not (end and end.start() < begin.start()):
            return line
        if end:
            self._watched = 0
            return line[end.end() :]
        last = _last_word(line)
        if _is_full_line(last):
            self._after_full = True
            return ""
        return "" if after_full and _is_short_end(last) else line

    def mask(self, line: str) -> str:
        """What of ``line`` may be sent; empty when nothing."""
        if self._watched:
            line = self._watch(line)
        out = []
        while line:
            if self._block:
                if end := _END.search(line):
                    self._block, line = "", line[end.end() :]
                elif self._continues(line):
                    break
                else:
                    self._block, self._watched, self._after_full = "", _WATCHED_LINES, False
                continue
            begin = _BEGIN.search(line)
            if begin is None:
                out.append(line)
                break
            out.append(line[: begin.start()] + REDACTED_PLACEHOLDER)
            self._block, self._watched = "head", 0
            line = line[begin.end() :]
            if not _END.search(line):
                out.append(KEY_OPEN_MARKER)
                break
        return "".join(out).strip()
