# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How wake words are written, checked and found in text. No state.

Issue #54 - Advanced Wake Word Detection Optimization; punctuation and the shared word checks (#20976).
"""

import unicodedata
from typing import List

MIN_WAKE_WORD_LENGTH = 2
MAX_WAKE_WORD_LENGTH = 50

# Issue #380: Module-level tuple for noise indicators in false positive detection
_NOISE_INDICATORS = ("said", "mentioned", "talking about", "the word", "called")


class WakeWordRefused(ValueError):
    """A change to the wake words that is not allowed; the message is safe to show."""


class WakeWordNotFound(WakeWordRefused):
    """The word to remove is not configured."""


def normalize_text(text: str) -> str:
    """Lower case, punctuation read as a space, single spaces: "Hey, AutoBot." -> "hey autobot".

    Only Unicode punctuation is replaced, so the combining marks of non-Latin scripts stay in their words.
    """
    spaced = "".join(" " if unicodedata.category(char).startswith("P") else char for char in text.lower())
    return " ".join(spaced.split())


def checked_wake_word(raw: str) -> str:
    """The stored form of one wake word; raises :class:`WakeWordRefused`."""
    word = normalize_text(raw)
    if not MIN_WAKE_WORD_LENGTH <= len(word) <= MAX_WAKE_WORD_LENGTH:
        raise WakeWordRefused(
            f"A wake word needs {MIN_WAKE_WORD_LENGTH} to {MAX_WAKE_WORD_LENGTH} characters besides punctuation."
        )
    return word


def add_word(words: List[str], raw: str) -> bool:
    """Append the checked word to *words*; False when it is already there."""
    word = checked_wake_word(raw)
    if word in {normalize_text(existing) for existing in words}:
        return False
    words.append(word)
    return True


def remove_word(words: List[str], raw: str) -> bool:
    """Remove the word from *words*; False when it is not there."""
    word = normalize_text(raw)
    for index, existing in enumerate(words):
        if normalize_text(existing) == word:
            del words[index]
            return True
    return False


def checked_wake_words(raw_words: List[str]) -> List[str]:
    """A whole new word list under the same checks: every word valid, no duplicates, at least one."""
    words: List[str] = []
    for raw in raw_words:
        add_word(words, raw)
    if not words:
        raise WakeWordRefused("At least one wake word must remain.")
    return words


#: What is dropped between the wake word and the message; quotes and brackets belong to the message.
_LEADING_SEPARATORS = (
    " \t\r\n,.:;!?-\u2013\u2014\u2026\u3001\u3002\uff0c\uff01\uff1f\uff1a\uff1b\u060c\u061f\u061b\u06d4"
)


def _normalized_with_sources(text: str) -> tuple[str, List[int]]:
    """``normalize_text(text)``, and for each of its characters the index in *text* it came from."""
    sources = [index for index, char in enumerate(text) for _ in char.lower()]
    spoken: List[str] = []
    kept: List[int] = []
    for char, source in zip(text.lower(), sources):
        if not (char.isspace() or unicodedata.category(char).startswith("P")):
            spoken.append(char)
            kept.append(source)
        elif spoken and spoken[-1] != " ":
            spoken.append(" ")
            kept.append(source)
    return "".join(spoken), kept


def command_after(text: str, wake_word: str) -> str:
    """What *text* says after the wake word, as it was written; '' when nothing follows (#20976)."""
    spoken, sources = _normalized_with_sources(text)
    wanted = normalize_text(wake_word)
    forms = (wanted, *_common_mishearings(wanted))
    found = [(spoken.find(form), -len(form)) for form in forms if form and form in spoken]
    if not found:
        return ""
    start, negative_length = min(found)
    end = spoken.find(" ", start - negative_length)  # the rest of the word the match ends in goes with it
    return "" if end < 0 else text[sources[end] :].lstrip(_LEADING_SEPARATORS).rstrip()


def contains_wake_word(text: str, wake_word: str) -> bool:
    """Check if text contains wake word with fuzzy matching (both already normalized)."""
    if not wake_word:
        return False
    # Exact match
    if wake_word in text:
        return True

    # Check for common mishearings
    return any(mishearing in text for mishearing in _common_mishearings(wake_word))


def _common_mishearings(wake_word: str) -> List[str]:
    """Get common mishearings for a wake word"""
    mishearings = []

    # AutoBot variations
    if "autobot" in wake_word:
        base = wake_word.replace("autobot", "")
        mishearings.extend(
            [
                f"{base}auto bot",
                f"{base}auto bought",
                f"{base}otto bot",
                f"{base}auto pot",
                f"{base}auto bots",
            ]
        )

    # "Hey" variations
    if wake_word.startswith("hey "):
        rest = wake_word[4:]
        mishearings.extend([f"hay {rest}", f"he {rest}", f"a {rest}"])

    # "OK" variations
    if wake_word.startswith("ok "):
        rest = wake_word[3:]
        mishearings.extend([f"okay {rest}", f"o k {rest}"])

    return mishearings


def effective_confidence(text: str, wake_word: str, base_confidence: float) -> float:
    """
    Calculate effective confidence considering multiple factors.

    Factors:
    - Base recognition confidence
    - Position of wake word in text
    - Presence of noise words
    - Text length relative to wake word
    """
    # Start with base confidence
    confidence = base_confidence

    # Bonus for wake word at start of utterance
    if text.startswith(wake_word):
        confidence *= 1.2

    # Penalty for very long text (likely false positive from conversation)
    text_ratio = len(wake_word) / max(len(text), 1)
    if text_ratio < 0.3:  # Wake word is small part of text
        confidence *= 0.7
    elif text_ratio > 0.8:  # Wake word is most of text (ideal)
        confidence *= 1.1

    # Penalty for noise words that indicate normal conversation (Issue #380). What follows a wake word that opens
    # the utterance is the person's message, which may hold any of them (#20976).
    if not text.startswith(wake_word) and any(noise in text for noise in _NOISE_INDICATORS):
        confidence *= 0.5

    # Cap confidence at 1.0
    return min(confidence, 1.0)
