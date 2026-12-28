# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Order- and negation-aware reading of a human's approval reply (#17494).

Unordered token-set membership discards negation: "do not approve" contains the
approve word and no deny word, so a set intersection reads it as consent. The
reader here is fail-closed by construction -- consent is granted only to a reply
made *entirely* of affirmative vocabulary with no negator, deny signal, hedge or
unknown word in it. Everything else is a refusal (a single, odd negation of an
approve word, or any deny signal) or no decision at all (contradictions, double
negatives, hedges, questions, unknown text), never approval.
"""

from __future__ import annotations

import re
import string
import unicodedata
from typing import NamedTuple, Optional

_APPROVE_WORDS = frozenset({"approve", "approved", "yes", "ok", "okay", "lgtm", "go", "allow", "allowed"})
_DENY_WORDS = frozenset({"deny", "denied", "no", "nope", "nah", "reject", "rejected", "stop", "block", "blocked"})
_EXPLICIT_APPROVE = frozenset({"approve", "approved"})
_EXPLICIT_REJECT = frozenset({"reject", "rejected"})
#: Anything that negates what follows. "don't" -> "dont" once apostrophes go.
_NEGATORS = frozenset(
    {"not", "never", "dont", "doesnt", "didnt", "wont", "cant", "cannot", "isnt", "arent", "wasnt"}
    | {"shouldnt", "wouldnt", "couldnt", "neither", "nor", "without", "nobody", "nothing", "hardly"}
)
#: Words that qualify consent; a reply carrying one is not an unconditional yes.
_HEDGES = frozenset({"maybe", "but", "unless", "if", "only", "except", "wait", "hold", "later", "perhaps", "until"})
#: Neutral words allowed around an affirmative without making it conditional.
_FILLER = frozenset({"ahead", "this", "that", "it", "please", "thanks", "thank", "you", "the", "request", "sure"})
#: Emoji are matched as bare code points: variation selectors and skin tones are
#: stripped first, so "👎🏽" and "✖️" read as "👎" and "✖".
_APPROVE_EMOJI = ("👍", "✅", "☑", "✔")
_DENY_EMOJI = ("👎", "❌", "🛑", "✖", "⛔", "🚫")
_EMOJI_MODIFIERS = frozenset("\ufe0e\ufe0f") | frozenset(chr(c) for c in range(0x1F3FB, 0x1F400))
#: Unicode categories of symbols we cannot read the polarity of (So, Sk). Any left
#: over after the known emoji are removed make the reply undecidable.
_UNKNOWN_SYMBOL_CATEGORIES = frozenset({"So", "Sk"})
_APOSTROPHES = re.compile(r"['\u2019\u02bc`]")
#: Letters and digits together: "ok2" is one unknown token, not "ok" plus a digit.
_WORD_RE = re.compile(r"[^\W_]+")


class _Reply(NamedTuple):
    words: tuple[str, ...]
    approve_emoji: bool
    deny_emoji: bool
    questioning: bool
    unknown_symbol: bool


def _normalise(text: str) -> str:
    """NFKC, then drop format characters (zero-width etc.) and emoji modifiers.

    Fullwidth text folds to ASCII and a zero-width character can no longer split
    or hide a word. Cross-script homoglyphs ("nоt" with a Cyrillic о) are left as
    they are: the token is then unknown, which never approves.
    """
    text = unicodedata.normalize("NFKC", text)
    return "".join(c for c in text if unicodedata.category(c) != "Cf" and c not in _EMOJI_MODIFIERS)


def normalise_explicit(text: str) -> str:
    """The reply folded for an exact-word comparison: NFKC, lowercase, trimmed, no trailing punctuation."""
    return _normalise(text).casefold().strip().rstrip(string.punctuation + string.whitespace)


def _scan(text: str) -> _Reply:
    text = _normalise(text)
    approve_emoji = any(e in text for e in _APPROVE_EMOJI)
    deny_emoji = any(e in text for e in _DENY_EMOJI)
    for emoji in _APPROVE_EMOJI + _DENY_EMOJI:
        text = text.replace(emoji, " ")
    unknown_symbol = any(unicodedata.category(c) in _UNKNOWN_SYMBOL_CATEGORIES for c in text)
    cleaned = _APOSTROPHES.sub("", text.casefold())
    words = tuple(_WORD_RE.findall(cleaned))
    return _Reply(words, approve_emoji, deny_emoji, "?" in text, unknown_symbol)


def explicit_thread_verdict(text: str) -> Optional[str]:
    """ "approved", "rejected", or None (stay pending) for a reply in a channel thread.

    For threads that carry no sender allowlist (Slack). Approval needs the explicit
    word AND :func:`parse_reply` agreeing, so it is a strict subset of an exact-word
    reader that tolerates case, trailing punctuation and Unicode folding: a casual
    "ok", a thumbs-up or "lgtm" never approves. Rejection is the
    safe superset: anything the parser reads as a refusal, or the exact words.

    NOTE: such a thread has no sender allowlist -- any participant can answer. The
    remote-delivery path closes that with ``allowed_senders`` (#14068); the Slack gap is #23292.
    """
    word = normalise_explicit(text)
    decision = parse_reply(text)
    if decision is True and word in _EXPLICIT_APPROVE:
        return "approved"
    if decision is False or word in _EXPLICIT_REJECT:
        return "rejected"
    return None


def _is_unconditional_yes(reply: _Reply) -> bool:
    """Every word is affirmative or neutral filler, and there is a yes to read."""
    allowed = _APPROVE_WORDS | _FILLER
    has_yes = reply.approve_emoji or any(w in _APPROVE_WORDS for w in reply.words)
    return has_yes and not reply.questioning and all(w in allowed for w in reply.words)


def parse_reply(text: str) -> Optional[bool]:
    """True to approve, False to deny, None when the reply decides nothing."""
    if not isinstance(text, str) or not text.strip():
        return None
    reply = _scan(text)
    if reply.unknown_symbol:
        return None  # a symbol we cannot read may be the opposite of what we can
    negators = sum(w in _NEGATORS for w in reply.words)
    denies = sum(w in _DENY_WORDS for w in reply.words)
    approves = sum(w in _APPROVE_WORDS for w in reply.words)
    if negators + denies == 0:
        if reply.deny_emoji:
            return None if (reply.approve_emoji or approves) else False
        return True if _is_unconditional_yes(reply) else None
    return _read_negated(reply, negators, denies, approves)


def _read_negated(reply: _Reply, negators: int, denies: int, approves: int) -> Optional[bool]:
    """A reply with a negator or deny word: refuse when clear, else decide nothing."""
    if reply.approve_emoji or (approves and denies):
        return None  # contradiction: a yes signal against a no signal
    if negators > 1 or (negators and denies):
        return None  # double negative: "not not", "don't deny", "don't stop"
    if approves or denies or reply.deny_emoji:
        return False  # one negated yes, or a plain refusal
    return None  # bare "not now": a negator with nothing to negate
