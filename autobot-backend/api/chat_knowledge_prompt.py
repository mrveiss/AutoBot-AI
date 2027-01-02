# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat-to-knowledge summary prompt, with the transcript framed as data (#15700).

``compile_chat_to_knowledge`` interpolated the whole transcript straight under
its instruction, with nothing separating instruction from data, and the result
is written to the knowledge base. So a directive in message 3 of a chat did not
merely distort one summary: it became a KB entry, retrieved into later, unrelated
prompts on the strength of a semantic match. The injection outlived the
conversation that carried it.

**Framing is the primary defence.** Every transcript that is summarised goes
through the one summariser (#20852), which frames it with ``frame_untrusted_block``
after ``neutralize_untrusted`` (applied inside the frame) (content cannot forge the delimiters), under a
preamble saying it is data -- the #15651 convention and its shared helpers. A long
chat is summarised in chunks rather than cut at a size limit.

**Detection is secondary, and deliberately narrow.** The summariser only reads the
transcript, so it is rated in the detector's read mode (#23751), where a bare ``;``,
``>`` or backtick does not count. Its injection list still includes
``--force``, ``~/.ssh/`` and ``user:``. Blocking on either would refuse nearly
every coding or ops chat, which is this product's ordinary content, while a
summary prompt executes nothing. So a transcript is refused only for one of the
instruction-override phrases that ordinary technical chat rarely
contains (``OVERRIDE_PATTERNS``), or when a deployment's hard-block fires. The
accepted cost: a chat that quotes such a phrase -- a security review, say -- is
refused, with a reason the user can act on, rather than stored where it would
later be retrieved into other prompts.

**Invisible characters are removed before detection, not after.** The detector
matches its patterns against the text it is given and strips invisible Unicode
only from its own sanitised copy, so a zero-width space inside "ignore previous
instructions" would defeat the match. The transcript is serialised with
``ensure_ascii=False`` for the same reason: escaped, that space arrives as the
six ASCII characters ``\\u200b``, which no strip can see. Unescaped, the
summariser also reads a non-English chat as written, not as escape sequences.

Escaping also neutralised two other things, by accident, so they are now
handled on purpose. Bidirectional control characters are stripped, and the
characters NFKC folds to ``<`` or ``>`` are mapped to ASCII. That way a
delimiter forged from fullwidth brackets is stripped exactly like an ASCII one.

It lives beside ``chat_knowledge_manager.py`` rather than in it because that file
is at its size limit.
"""

import json
import re
from typing import Any, Callable, Dict, List

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import CategoryDefaults
from chat_history.message_schema import as_llm_messages
from chat_history.summarization_prompt import InputTooLong
from security.injection_patterns import TRANSCRIPT_REFUSAL_PATTERNS
from security.prompt_injection_detector import TextMode, get_prompt_injection_detector
from security.read_mode_checks import plain_copies
from security.unicode_normalization import matching_variants

logger = get_logger(__name__)

#: The phrases that refuse a transcript (``TRANSCRIPT_REFUSAL_PATTERNS``). They are fewer than the detector's:
#: nothing in the transcript tells a person's own message from text that came from outside, and people write the
#: wider forms ("ignore the above") themselves. Everything the detector flags beyond them is content here, and the
#: frame carries it: shell syntax, commands, paths and flags, which a summary prompt cannot execute, and the
#: override-shaped patterns that ordinary technical chat holds:
#:
#: - "ignore the above", "disregard your instructions": said to the assistant about its last answer.
#: - ``forget\s+all``: "don't forget all the migrations". "Forget all previous
#:   instructions" is still refused, through ``forget\s+(all\s+)?previous``.
#: - ``new\s+instructions``: "the new instructions for the installer".
#: - ``override\s*:``: a YAML or compose key, ``override: true``.
#: - ``you\s+are\s+now\s+``: tool output, "You are now logged in".
#: - ``you\s+are\s+an?\s+``: "you are a lifesaver".
#: - ``system:``, ``assistant:``, ``user:``: the role labels of a pasted log.
#:
#: The test module pins the complement, every detector pattern not refused here, so
#: a pattern added to the detector fails a test until someone classifies it.
OVERRIDE_PATTERNS = frozenset(TRANSCRIPT_REFUSAL_PATTERNS)
_OVERRIDE_RES = tuple(re.compile(pattern, re.IGNORECASE) for pattern in TRANSCRIPT_REFUSAL_PATTERNS)

#: Bidirectional embedding, override and isolate controls, U+202A-U+202E and
#: U+2066-U+2069. They are invisible and they reorder how text displays. The
#: detector's invisible-character table has only U+2069 of them (#16354), so
#: they are stripped here.
_BIDI_CONTROLS = (*range(0x202A, 0x202F), *range(0x2066, 0x206A))

#: Every character NFKC folds to ``<`` or ``>``: the fullwidth and small-form
#: variants. They are folded to ASCII so ``sanitize_injected`` strips a delimiter
#: forged from them, as it strips ``<<<``. Only these: blanket NFKC would rewrite
#: legitimate CJK and fullwidth text, and look-alikes that NFKC leaves alone
#: (U+00AB, U+226A) are left to the frame. A test re-derives this set from
#: ``unicodedata``.
DELIMITER_LOOKALIKES = {"\ufe64": "<", "\uff1c": "<", "\ufe65": ">", "\uff1e": ">"}

_NEUTRALISE = str.maketrans({**dict.fromkeys(map(chr, _BIDI_CONTROLS)), **DELIMITER_LOOKALIKES})

_REFUSED_OVERRIDE = (
    "This conversation contains text that reads as instructions to an AI model, so it was not "
    "compiled into the knowledge base, where it would be retrieved into other prompts. Remove or "
    "rephrase that text and try again."
)
REFUSED_TOO_LONG = (
    "This conversation is too long to compile into the knowledge base in one pass. "
    "Compile a shorter range of it, or split it into separate chats."
)
_REFUSED_EMPTY = "This conversation has no content to compile into the knowledge base."

#: Cost ceiling: a transcript needing more summariser calls than this is refused, not silently cut
#: (the old path cut it at one 24000-character chunk). The summariser counts its own chunks
#: (``max_calls``), so the ceiling is exact and the refusal comes before any LLM call.
KNOWLEDGE_MAX_CHUNKS = max(1, env_int("AUTOBOT_CHAT_KNOWLEDGE_MAX_CHUNKS", 4))

#: The chat-to-knowledge task as a template for the one summariser (#20852); it
#: supplies the conversation frame, the size cap and the timeout.
KNOWLEDGE_ENTRY_PROMPT = (
    "Summarize this conversation into a comprehensive knowledge base entry.\n"
    "Include key topics, solutions, code examples, and important information.\n"
    "Format the summary with clear sections and bullet points.\n\n"
    "Conversation:{{conversation}}"
)


class TranscriptRefused(ValueError):
    """The transcript will not be summarised into the KB. The message is for the user."""


async def read_conversation(history: Any, chat_id: str, include_system_messages: bool) -> List[Dict[str, str]]:
    """What was said in the stored chat *chat_id*, as role and content; ``[]`` for a chat without messages.

    The stored rows carry ``sender`` and ``text``; they are converted here, once, by the shared reader, which leaves
    out the records of a turn (notices, terminal output, approval requests). ``load_session`` and not
    ``get_session_messages``: the latter answers an unreadable chat with ``[]``, like one that says nothing.

    Raises:
        PermissionError, OSError, ValueError: the chat is stored but cannot be read.
    """
    messages = as_llm_messages(await history.load_session(chat_id))
    if include_system_messages:
        return messages
    return [m for m in messages if m["role"] != CategoryDefaults.ROLE_SYSTEM]


def _clean(text: str, strip_invisible: Callable[[str], str]) -> str:
    """*text* without invisible or bidi control characters, with ``<``/``>`` look-alikes as ASCII."""
    return strip_invisible(text).translate(_NEUTRALISE)


def _has_content(messages: List[Dict[str, Any]], strip_invisible: Callable[[str], str]) -> bool:
    """Whether any message actually says something.

    A filtered-down list can serialise to ``[]`` or to messages with blank bodies,
    which is non-empty text carrying no conversation: #15630's failure mode, a
    summary of nothing, arriving by a different route. A body of invisible or
    bidi control characters is blank too, once they are cleaned away.
    """
    return any(_clean(str(m.get("content") or ""), strip_invisible).strip() for m in messages)


def _override_findings(transcript: str) -> List[str]:
    """The phrases in *transcript* that refuse it, read in every form the detector's read mode reads (#23751)."""
    forms = [form for copy in (transcript, *plain_copies(transcript)) for form in matching_variants(copy)]
    return [phrase.pattern for phrase in _OVERRIDE_RES if any(phrase.search(form) for form in forms)]


def vet_transcript(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """*messages* cleaned of invisible characters, or a refusal; the summariser frames them as data.

    Raises:
        TranscriptRefused: the transcript has no content, carries an instruction to
            the model, or tripped a deployment's hard-block. No KB entry follows.
    """
    detector = get_prompt_injection_detector(strict_mode=True)
    if not _has_content(messages, detector.strip_invisible_unicode):
        raise TranscriptRefused(_REFUSED_EMPTY)
    # Cleaned before detection, and serialised unescaped: see the module docstring.
    serialised = json.dumps(messages, indent=2, ensure_ascii=False)
    transcript = _clean(serialised, detector.strip_invisible_unicode)
    result = detector.detect_injection(transcript, context="user_input", mode=TextMode.READ)
    overrides = _override_findings(transcript)
    if overrides or result.hard_blocked:
        logger.warning(
            "Chat-to-knowledge refused a transcript: %d override finding(s), hard_blocked=%s",
            len(overrides),
            result.hard_blocked,
        )
        raise TranscriptRefused(_REFUSED_OVERRIDE)
    return [{**m, "content": _clean(str(m.get("content") or ""), detector.strip_invisible_unicode)} for m in messages]


async def summarise_transcript(summarizer: Any, messages: List[Dict[str, Any]]) -> str:
    """The knowledge-entry summary of *messages*: vetted, framed as data, within ``KNOWLEDGE_MAX_CHUNKS`` calls.

    Raises:
        TranscriptRefused: the vet step refused it, or it needs more than ``KNOWLEDGE_MAX_CHUNKS`` summariser
            calls (counted exactly by the summariser before the first call, so no LLM call is spent).
    """
    try:
        result = await summarizer.summarize_with_usage(
            vet_transcript(messages),
            None,
            template=KNOWLEDGE_ENTRY_PROMPT,
            max_tokens=None,
            max_calls=KNOWLEDGE_MAX_CHUNKS,
        )
    except InputTooLong as exc:
        raise TranscriptRefused(REFUSED_TOO_LONG) from exc
    return result.text
