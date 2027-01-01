# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How wake words are written, checked and found in text. No state.

Issue #54 - Advanced Wake Word Detection Optimization; punctuation and the shared word checks (#20976).
"""

import unicodedata
from typing import Iterator, List, Optional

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
    return _normalized_with_sources(text)[0].rstrip()


def _normalized_with_sources(text: str) -> tuple[str, List[int]]:
    """The normalised form of *text*, and for each of its characters the index in *text* it came from.

    The one rule of :func:`normalize_text`; here a trailing separator is still on.
    """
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
    " \t\r\n,.:;!?-\u2013\u2014\u2026\u3001\u3002\uff0c\uff01\uff1f\uff1a\uff1b\u060c\u061f\u061b\u06d4\u17d4\u104b"
)
#: Marks that end a sentence only with a space after them ("3.5" is not two sentences).
_SPACED_SENTENCE_ENDS = ".!?"
#: Marks of other scripts, and the joined ones, that end a sentence wherever they stand.
_SENTENCE_ENDS = (
    "\u3002\uff01\uff1f\uff61\u061f\u06d4\u0964\u0965\u0589\u1362\u17d4\u104b\u2026\u203c\u2047\u2048\u2049"
)
#: Sounds of hesitation a sentence may open with before the wake word. Words that mean something are not here.
_HESITATIONS = frozenset({"um", "umm", "uh", "uhm", "er", "erm", "hmm", "hm", "mm", "ah", "eh"})
#: Scripts written without spaces between words (by their Unicode names).
_UNSPACED_SCRIPTS = ("CJK", "HIRAGANA", "KATAKANA", "HALFWIDTH KATAKANA", "THAI", "LAO", "KHMER", "MYANMAR")


def _unspaced(char: str) -> bool:
    return unicodedata.name(char, "").startswith(_UNSPACED_SCRIPTS)


def _spaced_word_ends(spoken: str, end: int) -> bool:
    """Whether a word ends at ``spoken[end]``: a space, the end, or a script that does not separate words."""
    return end >= len(spoken) or spoken[end] == " " or _unspaced(spoken[end - 1]) or _unspaced(spoken[end])


def _word_ends(text: str, spoken: str, sources: List[int], end: int) -> bool:
    """As :func:`_spaced_word_ends`, and an apostrophe or hyphen inside a word of *text* does not end it."""
    if not _spaced_word_ends(spoken, end):
        return False
    if end >= len(spoken) or spoken[end] != " ":
        return True
    at = sources[end]
    return not (text[at] in "'\u2019-" and text[at + 1 : at + 2].isalnum())


def _sentence_starts(text: str, spoken: str, sources: List[int]) -> List[int]:
    """Where a sentence of *text* begins, as indexes into its normalised form."""
    starts = [0]
    for index, char in enumerate(spoken[:-1]):
        if char != " ":
            continue
        gap = text[sources[index] : sources[index + 1]]
        spaced = any(mark in gap for mark in _SPACED_SENTENCE_ENDS) and any(mark.isspace() for mark in gap)
        if spaced or any(mark in gap for mark in _SENTENCE_ENDS):
            starts.append(index + 1)
    return starts


def _past_hesitations(spoken: str, start: int) -> int:
    """*start*, moved over the hesitation sounds that stand there."""
    while (end := spoken.find(" ", start)) >= 0 and spoken[start:end] in _HESITATIONS:
        start = end + 1
    return start


def _starts(text: str, spoken: str, sources: List[int]) -> Iterator[tuple[int, bool]]:
    """Where a wake word may stand, in order, each with whether that is still in the first sentence.

    A sentence start an earlier walk over hesitations has passed is not walked again.
    """
    reached = -1
    for number, sentence in enumerate(_sentence_starts(text, spoken, sources)):
        if sentence <= reached:
            continue
        reached = _past_hesitations(spoken, sentence)
        for start in dict.fromkeys((sentence, reached)):
            yield start, number == 0


def _forms(wake_words: List[str]) -> List[str]:
    """Every wake word and mishearing of one, the longest first."""
    words = [word for word in map(normalize_text, wake_words) if word]
    forms = {form for word in words for form in (word, *_common_mishearings(word))}
    return sorted(forms, key=len, reverse=True)


def command_after(text: str, wake_words: List[str]) -> Optional[tuple[str, bool]]:
    """What *text* says to AutoBot: the words after a wake word that begins it or one of its sentences (#20976).

    The words, and whether that wake word stood in the first sentence. The words are '' when it stands alone; None
    when no sentence begins with one, so nobody was addressed. The first such sentence counts, and in it the longest
    wake word. A mishearing of one counts in the first sentence only:
    later, "Mr. Otto Bot" is a name, not an address.
    """
    spoken, sources = _normalized_with_sources(text)
    spoken = spoken.rstrip()
    forms = _forms(wake_words)
    configured = sorted(filter(None, map(normalize_text, wake_words)), key=len, reverse=True)
    for start, first in _starts(text, spoken, sources):
        for form in forms if first else configured:
            end = start + len(form)
            if spoken.startswith(form, start) and _word_ends(text, spoken, sources, end):
                rest = "" if end >= len(spoken) else text[sources[end] :]
                return rest.lstrip(_LEADING_SEPARATORS).rstrip(), first
    return None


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


def _opens_with(text: str, wake_word: str) -> bool:
    """Whether *text* begins with the wake word or a mishearing of it, as a whole word (both normalised)."""
    start = _past_hesitations(text, 0)
    return any(
        text.startswith(form, start) and _spaced_word_ends(text, start + len(form)) for form in _forms([wake_word])
    )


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
    if not _opens_with(text, wake_word) and any(noise in text for noise in _NOISE_INDICATORS):
        confidence *= 0.5

    return min(confidence, 1.0)  # cap at 1.0
