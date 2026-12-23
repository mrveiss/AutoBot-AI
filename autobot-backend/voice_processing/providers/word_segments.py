# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Group an engine's word chunks into readable segments that keep their word times (#23662)."""

from autobot_shared.env_registry import env

_SENTENCE_END = (".", "!", "?", "…")


def words_of(chunks: list[dict]) -> list[dict]:
    """``{"word", "start", "end"}`` for each timed chunk; a word the engine did not time is dropped from the times."""
    words = []
    for chunk in chunks:
        start, end = chunk.get("timestamp") or (None, None)
        text = (chunk.get("text") or "").strip()
        if text and start is not None:
            words.append({"word": text, "start": float(start), "end": float(end if end is not None else start)})
    return words


def _closes(group: list[dict], following: dict) -> bool:
    last = group[-1]
    if last["word"].endswith(_SENTENCE_END) or following["start"] - last["end"] > env(
        "AUTOBOT_WORD_SEGMENT_MAX_GAP_SECONDS"
    ):
        return True
    return last["end"] - group[0]["start"] >= env("AUTOBOT_WORD_SEGMENT_MAX_SECONDS")


def group_words(words: list[dict]) -> list[list[dict]]:
    """Cut at sentence ends, pauses and overlong runs."""
    groups: list[list[dict]] = []
    for word in words:
        if groups and not _closes(groups[-1], word):
            groups[-1].append(word)
        else:
            groups.append([word])
    return groups
