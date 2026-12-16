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
from typing import NamedTuple, Optional

_APPROVE_WORDS = frozenset({"approve", "approved", "yes", "ok", "okay", "lgtm", "go", "allow", "allowed"})
_DENY_WORDS = frozenset({"deny", "denied", "no", "nope", "nah", "reject", "rejected", "stop", "block", "blocked"})
#: Anything that negates what follows. "don't" -> "dont" once apostrophes go.
_NEGATORS = frozenset(
    {"not", "never", "dont", "doesnt", "didnt", "wont", "cant", "cannot", "isnt", "arent", "wasnt"}
    | {"shouldnt", "wouldnt", "couldnt", "neither", "nor", "without", "nobody", "nothing", "hardly"}
)
#: Words that qualify consent; a reply carrying one is not an unconditional yes.
_HEDGES = frozenset({"maybe", "but", "unless", "if", "only", "except", "wait", "hold", "later", "perhaps", "until"})
#: Neutral words allowed around an affirmative without making it conditional.
_FILLER = frozenset({"ahead", "this", "that", "it", "please", "thanks", "thank", "you", "the", "request", "sure"})
_APPROVE_EMOJI = ("👍", "✅", "☑️", "✔️")
_DENY_EMOJI = ("👎", "❌", "🛑", "✖️")
_APOSTROPHES = re.compile(r"['’ʼ`]")
_WORD_RE = re.compile(r"[^\W\d_]+")


class _Reply(NamedTuple):
    words: tuple[str, ...]
    approve_emoji: bool
    deny_emoji: bool
    questioning: bool


def _scan(text: str) -> _Reply:
    approve_emoji = any(e in text for e in _APPROVE_EMOJI)
    deny_emoji = any(e in text for e in _DENY_EMOJI)
    for emoji in _APPROVE_EMOJI + _DENY_EMOJI:
        text = text.replace(emoji, " ")
    cleaned = _APOSTROPHES.sub("", text.casefold())
    return _Reply(tuple(_WORD_RE.findall(cleaned)), approve_emoji, deny_emoji, "?" in text)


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
