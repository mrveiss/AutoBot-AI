# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The arithmetic of splitting and joining segments (#23667). Pure functions over segment rows.

``original_text`` keeps what the engine produced: an unedited segment splits it with the text; once a
segment has been edited, the first half keeps the whole engine text and the second holds none, and a
join concatenates the two, so nothing the engine said is lost either way.
"""

#: The longest text a segment may hold after a correction; a longer one could not be edited again.
MAX_SEGMENT_CHARS = 5000
JOINED_TOO_LONG = f"Together the two segments are longer than {MAX_SEGMENT_CHARS} characters."
SPLIT_NEEDS_WORDS = "The split point must leave words on both sides."


class CorrectionError(ValueError):
    """A correction that cannot be applied as asked."""


def _word_start(text: str, position: int) -> int:
    """*position* moved back to the start of the word it falls in."""
    while 0 < position < len(text) and not text[position - 1].isspace() and not text[position].isspace():
        position -= 1
    return position


def words_for_text(words: list | None, text: str) -> list | None:
    """*words* saying what the edited *text* says; their times are kept only when the word count still fits."""
    spoken = text.split()
    if not words or len(words) != len(spoken):
        return None
    return [{**timed, "word": word} for timed, word in zip(words, spoken)]


def _split_times(segment: dict, head: str, share: float) -> tuple[float, float, list | None, list | None]:
    """``(first end, second start, first words, second words)``: word times when they fit the text."""
    words = segment.get("words")
    count = len(head.split())
    if words and len(words) == len(segment["text"].split()) and 0 < count < len(words):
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
        "text": f"{first['text']} {second['text']}".strip(),
        "original_text": f"{first['original_text']} {second['original_text']}".strip(),
        "start_time": min(first["start_time"], second["start_time"]),
        "end_time": max(first["end_time"], second["end_time"]),
        "words": words,
        "is_overlap": bool(first["is_overlap"] or second["is_overlap"]),
    }
