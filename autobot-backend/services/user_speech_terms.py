# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each user's names and project terms for speech recognition (#20099).

Kept with the account preferences (``api/users.py``): Redis ``user:{id}:preferences:speech_terms``, one JSON list,
no expiry. The user id is the one that owns the user's recordings. Terms are never logged.
"""

import json
import unicodedata
from contextlib import asynccontextmanager
from typing import AsyncIterator

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import RedisDatabase, get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value

logger = get_logger(__name__)

MAX_TERMS = 50
MAX_TERM_CHARS = 40

#: Control characters, lone surrogates and line and paragraph separators. Format characters stay: the joiners
#: are part of ordinary words in several scripts.
_REFUSED_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})


class TermsRefused(ValueError):
    """A list that is not stored; ``code`` says why. Neither carries a term."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _clean_term(raw: str) -> str:
    if any(unicodedata.category(char) in _REFUSED_CATEGORIES for char in raw):
        raise TermsRefused("control_characters")
    term = raw.strip()
    if not term:
        raise TermsRefused("empty")
    if len(term) > MAX_TERM_CHARS:
        raise TermsRefused("too_long")
    if "<|" in term:  # the decoder's own control tokens, which its tokenizer refuses in a prompt
        raise TermsRefused("reserved")
    return term


def clean_terms(raw: list[str]) -> list[str]:
    """*raw* trimmed, each term once, in order. Raises :class:`TermsRefused`."""
    terms = list(dict.fromkeys(_clean_term(item) for item in raw))
    if len(terms) > MAX_TERMS:
        raise TermsRefused("too_many")
    return terms


def _key(user_id: str) -> str:
    return f"user:{user_id}:preferences:speech_terms"


async def read_terms(user_id: str) -> list[str]:
    """The user's terms, [] when there are none. Raises when the store cannot be read."""
    client = await get_async_redis_client(database=RedisDatabase.MAIN)
    raw = await client.get(_key(user_id))
    return [] if raw is None else clean_terms(json.loads(decode_redis_value(raw)))


async def save_terms(user_id: str, terms: list[str]) -> list[str]:
    """Replace the user's list with *terms*, cleaned; an empty list removes it."""
    cleaned = clean_terms(terms)
    client = await get_async_redis_client(database=RedisDatabase.MAIN)
    if cleaned:
        await client.set(_key(user_id), json.dumps(cleaned, ensure_ascii=False))
    else:
        await client.delete(_key(user_id))
    return cleaned


async def _terms_for_recognition(user_id: str) -> list[str]:
    """As :func:`read_terms`, but speech is still recognised, unhinted, when the list cannot be read."""
    try:
        return await read_terms(user_id)
    except Exception as exc:  # the hint is optional; only the type is logged, never a term
        logger.warning("Speech terms could not be read; recognising without them: %s", type(exc).__name__)
        return []


@asynccontextmanager
async def terms_of(user_id: str | None) -> AsyncIterator[None]:
    """Within the block, speech is hinted with *user_id*'s terms only; without an id, with none."""
    from media.audio.term_hint import hinting  # here: the media package does not import inertly

    terms = await _terms_for_recognition(str(user_id)) if user_id else []
    with hinting(terms):
        yield
