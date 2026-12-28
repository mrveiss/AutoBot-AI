# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The arithmetic of splitting and joining segments (#23667). Pure functions over segment rows.

``original_text`` keeps what the engine produced: an unedited segment splits it with the text; once a
segment has been edited, the first half keeps the whole engine text and the second holds none, and a
join concatenates the two, so nothing the engine said is lost either way.
"""

import unicodedata

#: Code point ranges of scripts written without spaces between words: Thai, Lao, Myanmar, Khmer, the CJK
#: punctuation, kana and ideograph blocks, and the full-width and half-width forms.
_UNSPACED = (
    (0x0E00, 0x0EFF),
    (0x1000, 0x109F),
    (0x1780, 0x17FF),
    (0x3000, 0x30FF),
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0xF900, 0xFAFF),
    (0xFF00, 0xFF9F),
    (0x20000, 0x3FFFF),
)

#: The longest text a segment may hold after a correction; a longer one could not be edited again.
MAX_SEGMENT_CHARS = 5000
JOINED_TOO_LONG = f"Together the two segments are longer than {MAX_SEGMENT_CHARS} characters."
SPLIT_NEEDS_WORDS = "The split point must leave words on both sides."


class CorrectionError(ValueError):
    """A correction that cannot be applied as asked."""


def _unspaced(char: str) -> bool:
    return any(first <= ord(char) <= last for first, last in _UNSPACED)


def _is_boundary(text: str, position: int) -> bool:
    """Whether a cut before *position* falls between words."""
    before, after = text[position - 1], text[position]
    if before.isspace() or after.isspace():
        return True
    if unicodedata.category(after).startswith("M"):
        return False  # a mark belongs to the character before it
    return _unspaced(before) or _unspaced(after)


def _word_start(text: str, position: int) -> int:
    """*position* moved back to the start of the word it falls in; without spaces, any character starts one."""
    while 0 < position < len(text) and not _is_boundary(text, position):
        position -= 1
    return position


def _words_before(words: list, text: str, head: str) -> int | None:
    """How many of *words* say *head*; None when the words do not say *text* or none ends where it does."""
    rest = text.strip()[len(head) :]
    if (not rest or rest[0].isspace()) and len(words) == len(text.split()):  # a cut between two tokens
        return len(head.split())
    spoken = ["".join(word["word"].split()) for word in words]
    if "".join(spoken) != "".join(text.split()):
        return None
    wanted, said = len("".join(head.split())), 0
    for count, word in enumerate(spoken, 1):
        said += len(word)
        if said == wanted:
            return count
    return None


def _joined(first: str, second: str) -> str:
    """The two texts as one, with a space only where one belongs.

    Where a script writes none, a split leaves a space it removed at the end of the first half.
    """
    if not first or not second:
        return first or second
    if first[-1].isspace() or _unspaced(first[-1]) or _unspaced(second[0]):
        return first + second
    return f"{first} {second}"


def _kept_separator(text: str, position: int, head: str, tail: str) -> str:
    """The white space a cut at *position* removes, when joining could not tell that there was any."""
    if not (_unspaced(head[-1]) or _unspaced(tail[0])):
        return ""
    before, after = text[:position], text[position:]
    return before[len(before.rstrip()) :] + after[: len(after) - len(after.lstrip())]


def words_for_text(words: list | None, text: str) -> list | None:
    """*words* saying what the edited *text* says; their times are kept only when the word count still fits."""
    spoken = text.split()
    if not words or len(words) != len(spoken):
        return None
    return [{**timed, "word": word} for timed, word in zip(words, spoken)]


def _split_times(segment: dict, head: str, share: float) -> tuple[float, float, list | None, list | None]:
    """``(first end, second start, first words, second words)``: word times when they fit the text."""
    words = segment.get("words")
    count = _words_before(words, segment["text"], head) if words else None
    if count and count < len(words):
        return words[count - 1]["end"], words[count]["start"], words[:count], words[count:]
    cut = segment["start_time"] + (segment["end_time"] - segment["start_time"]) * share
    return cut, cut, None, None


def split_segment(segment: dict, position: int) -> tuple[dict, dict]:
    """The two segments made by cutting *segment* before the word at character *position*."""
    text = segment["text"]
    position = _word_start(text, position)
    head, tail = text[:position].strip(), text[position:].strip()
    if not head or not tail:
        raise CorrectionError(SPLIT_NEEDS_WORDS)
    first_end, second_start, first_words, second_words = _split_times(segment, head, position / len(text))
    head += _kept_separator(text, position, head, tail)
    tail += text[len(text.rstrip()) :]  # what an earlier cut left at the end stays with the end
    unedited = segment["original_text"] == text
    first = {
        "text": head,
        "original_text": head if unedited else segment["original_text"],
        "start_time": segment["start_time"],
        "end_time": max(segment["start_time"], min(first_end, segment["end_time"])),
        "words": first_words,
    }
    second = {
        "text": tail,
        "original_text": tail if unedited else "",
        "start_time": max(first["start_time"], min(second_start, segment["end_time"])),
        "end_time": segment["end_time"],
        "words": second_words,
    }
    return first, second


def join_segments(first: dict, second: dict) -> dict:
    """One segment holding both; word times survive only if both halves had them."""
    words = None
    if first.get("words") and second.get("words"):
        words = first["words"] + second["words"]
    return {
        "text": _joined(first["text"], second["text"]),
        "original_text": _joined(first["original_text"], second["original_text"]),
        "start_time": min(first["start_time"], second["start_time"]),
        "end_time": max(first["end_time"], second["end_time"]),
        "words": words,
        "is_overlap": bool(first["is_overlap"] or second["is_overlap"]),
    }
