# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/transcriber/ai/context.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Transcript text for LLM analysis, and the analysis of a long transcript in parts (#23676)."""

import hashlib
import re
from contextlib import aclosing
from dataclasses import dataclass
from typing import AsyncGenerator, AsyncIterator, Callable

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from llm_shared.models import INCOMPLETE_FINISH_REASON
from services.chat_budget_gate import ChatBudgetExceeded
from services.llm_fallback_chain import ProviderNotAllowed
from transcriber.util import format_timestamp as _fmt_ts
from utils.async_stream_processor import LIMIT_REACHED, PARTIAL_ANSWER_ERROR

_LANGUAGE_CODE = re.compile(r"[a-z]{2,3}(-[A-Za-z]+)?")


@dataclass(frozen=True)
class Part:
    """A run of consecutive segments that fits one model call."""

    text: str
    start: float
    end: float


def _line(seg: dict) -> str:
    return f"[{seg['speaker_name']}, {_fmt_ts(seg['start'])}] {seg['text']}"


def build_context(segments: list[dict], *, max_chars: int | None = None) -> str:
    limit = max_chars or env("AUTOBOT_TRANSCRIPT_PART_CHARS")
    lines = []
    total = 0
    for seg in segments:
        line = _line(seg)
        if lines and total + len(line) > limit:
            lines.append(f"\n... (transcript truncated at {limit} characters)")
            break
        lines.append(line)
        total += len(line)
    return "\n".join(lines)


def split_into_parts(segments: list[dict], *, max_chars: int | None = None) -> list[Part]:
    """Every segment in exactly one part; a segment longer than a part is a part of its own."""
    limit = max_chars or env("AUTOBOT_TRANSCRIPT_PART_CHARS")
    groups: list[list[dict]] = []
    total = 0
    for seg in segments:
        size = len(_line(seg))
        if not groups or total + size > limit:
            groups.append([])
            total = 0
        groups[-1].append(seg)
        total += size
    return [Part("\n".join(map(_line, g)), g[0]["start"], max(s.get("end", s["start"]) for s in g)) for g in groups]


class Transcript(str):
    """The whole transcript as text, keeping the segments so that a long one is analysed in parts."""

    def __new__(cls, segments: list[dict]) -> "Transcript":
        made = super().__new__(cls, "\n".join(map(_line, segments)))
        made.segments = segments
        return made


def time_ranges(ranges: list) -> str:
    return ", ".join(f"{_fmt_ts(start)}-{_fmt_ts(end)}" for start, end in ranges)


def fingerprint(segments: list[dict]) -> str:
    """Changes whenever a text, speaker name, time or segment boundary does."""
    stated = "\n".join(f"{seg['start']!r} {seg.get('end')!r} {_line(seg)}" for seg in segments)
    return hashlib.sha256(stated.encode("utf-8")).hexdigest()


def main_language(segments: list[dict]) -> str | None:
    """The one language code every speaker is recorded with; None when they differ or one is not recorded.

    A speaker's code says which language they spoke most, not which one a segment is in, so times under
    different codes cannot be added up: the model is then asked for the language most of the transcript is in.
    """
    codes = {seg.get("speaker_language") or "" for seg in segments}
    if len(codes) != 1:  # a speaker without a code may be the one who says most
        return None
    code = codes.pop()
    return code if _LANGUAGE_CODE.fullmatch(code) else None


logger = get_logger(__name__)

#: ``(system prompt, user text) -> streamed reply`` -- the caller's LLM path, with its spend attribution.
Ask = Callable[[str, str], AsyncIterator[str]]

_PART_NOTE = "\nThe transcript below is one part of a longer one. Report only what is in this part."
_MERGE_NOTE = (
    "\nThe text below is a set of partial results, each for a consecutive part of one transcript, in order. "
    "Combine them into one result for the whole. Keep every decision and action item with its speaker and time. "
    "Do not add anything that is not in them."
)


async def whole_answer(
    stream: Callable[..., AsyncGenerator[str, None]], messages: list[dict], **kwargs
) -> AsyncIterator[str]:
    """``stream``'s chunks; an answer our size limit cut raises after them, as any broken answer does (#24603)."""
    sink: dict = {}
    async with aclosing(stream(messages, usage_sink=sink, **kwargs)) as chunks:
        async for chunk in chunks:
            yield chunk
    if sink.get("done_reason") == INCOMPLETE_FINISH_REASON:
        raise RuntimeError(f"{PARTIAL_ANSWER_ERROR}: {LIMIT_REACHED}")


async def _collect(ask: Ask, system_prompt: str, text: str) -> str | None:
    """One whole reply, or None when the call failed or said nothing."""
    try:
        reply = "".join([chunk async for chunk in ask(system_prompt, text)])
    except (ChatBudgetExceeded, ProviderNotAllowed):
        raise
    except Exception:
        logger.exception("transcript analysis call failed")
        return None
    return reply if reply.strip() else None


def _group(partials: list[str], limit: int) -> list[list[str]]:
    """Neighbouring results up to the part size, at least two each so that every round shrinks."""
    groups: list[list[str]] = []
    total = 0
    for text in partials:
        if not groups or (len(groups[-1]) >= 2 and total + len(text) > limit):
            groups.append([])
            total = 0
        groups[-1].append(text)
        total += len(text)
    return groups


async def _combine(partials: list[str], system_prompt: str, ask: Ask) -> str:
    """Merge rounds until one result is left; a failed merge keeps its inputs as they are."""
    while len(partials) > 1:
        merged = []
        for group in _group(partials, env("AUTOBOT_TRANSCRIPT_PART_CHARS")):
            joined = "\n\n".join(group)
            reply = await _collect(ask, system_prompt + _MERGE_NOTE, joined) if len(group) > 1 else joined
            merged.append(reply or joined)
        partials = merged
    return partials[0]


async def analyse_parts(parts: list[Part], system_prompt: str, ask: Ask) -> AsyncIterator[dict]:
    """Yield progress per part, the time ranges that failed, then the combined content."""
    partials, missing = [], []
    for done, part in enumerate(parts):
        yield {"progress": {"done": done, "total": len(parts)}}
        reply = await _collect(ask, system_prompt + _PART_NOTE, part.text)
        if reply is None:
            missing.append([part.start, part.end])
        else:
            partials.append(reply)
    if missing:
        yield {"missing": missing}
    if not partials:
        raise RuntimeError("no part of the transcript could be analysed")
    yield {"progress": {"done": len(parts), "total": len(parts)}}
    yield {"content": await _combine(partials, system_prompt, ask)}
