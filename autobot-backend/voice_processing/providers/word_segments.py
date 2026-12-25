# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Group an engine's word chunks into readable segments that keep their word times (#23662)."""

from autobot_shared.env_registry import env

_SENTENCE_END = (".", "!", "?", "…", "。", "！", "？")


def words_of(chunks: list[dict]) -> list[dict]:
    """``{"word", "start", "end", "raw"}`` for each chunk with text; empty when the engine timed none of them.

    ``raw`` keeps the engine's own spacing, which some scripts do not use. A word without a time takes the end of
    the one before it, so its text is never lost.
    """
    words: list[dict] = []
    if not any((chunk.get("timestamp") or (None,))[0] is not None for chunk in chunks):
        return words
    for chunk in chunks:
        raw = chunk.get("text") or ""
        if not raw.strip():
            continue
        start, end = chunk.get("timestamp") or (None, None)
        if start is None:
            start = words[-1]["end"] if words else 0.0
        times = {"start": float(start), "end": float(end if end is not None else start)}
        words.append({"word": raw.strip(), **times, "raw": raw})
    return words


def group_text(group: list[dict]) -> str:
    """The group's text as the engine spaced it."""
    return "".join(word["raw"] for word in group).strip()


def _closes(group: list[dict], following: dict) -> bool:
    last = group[-1]
    if last["word"].endswith(_SENTENCE_END) or following["start"] - last["end"] > env(
        "AUTOBOT_WORD_SEGMENT_MAX_GAP_SECONDS"
    ):
        return True
    return following["end"] - group[0]["start"] > env("AUTOBOT_WORD_SEGMENT_MAX_SECONDS")


def group_words(words: list[dict]) -> list[list[dict]]:
    """Cut at sentence ends, pauses and overlong runs."""
    groups: list[list[dict]] = []
    for word in words:
        if groups and not _closes(groups[-1], word):
            groups[-1].append(word)
        else:
            groups.append([word])
    return groups
