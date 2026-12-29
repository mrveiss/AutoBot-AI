# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A text read another way (decoded, normalised) that still knows where each character was written (#24000)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence, Tuple

#: ``(begin, end, replacement)``; edits are in order, do not overlap and each replaces at least one character.
Edit = Tuple[int, int, str]


def apply_edits(text: str, edits: Sequence[Edit]) -> str:
    """*text* with every edit made."""
    pieces, done = [], 0
    for begin, end, new in edits:
        pieces += [text[done:begin], new]
        done = end
    return "".join([*pieces, text[done:]])


@dataclass
class Spelling:
    """*text*, and for each of its characters the slice of the original it stands for."""

    text: str
    begins: list
    ends: list

    @classmethod
    def of(cls, original: str) -> "Spelling":
        return cls(original, list(range(len(original))), list(range(1, len(original) + 1)))

    def rewrite(self, edits: Sequence[Edit]) -> "Spelling":
        """This reading with *edits* made; a new character stands for everything its edit replaced."""
        if not edits:
            return self
        begins: list = []
        ends: list = []
        done = 0
        for begin, end, new in edits:
            begins += self.begins[done:begin] + [self.begins[begin]] * len(new)
            ends += self.ends[done:begin] + [self.ends[end - 1]] * len(new)
            done = end
        return Spelling(apply_edits(self.text, edits), begins + self.begins[done:], ends + self.ends[done:])

    def span(self, start: int, stop: int) -> Tuple[int, int]:
        """The original slice behind ``text[start:stop]`` (``stop > start``)."""
        return self.begins[start], self.ends[stop - 1]
