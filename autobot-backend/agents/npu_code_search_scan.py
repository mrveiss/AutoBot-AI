# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Reading one source's code index in batches, and matching BUILT-IN patterns over it (#24409, #18999).

Patterns here are compiled ``re.Pattern`` objects written in this code base. No request or agent payload
can carry one, and that is the point: Python's ``re`` cannot be interrupted, so a typed pattern has no
honest time limit and the ``regex`` search type is not offered to callers.
"""

import asyncio
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List, Mapping, Set, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_scan import REDIS_SCAN_COUNT, scan_keys
from utils.line_index import LineIndex

logger = get_logger(__name__)

#: The answer to a caller who asks for ``search_type="regex"``.
REGEX_NOT_OFFERED = (
    "Regex search is not offered: a typed pattern cannot be given a time limit. Use exact, semantic or element."
)

_WORD = re.compile(r"\w+")


class CodeIndexError(RuntimeError):
    """The index could not be built or read: a failure, never an empty result. Its text holds no path."""


@dataclass(frozen=True)
class ScanPattern:
    """One built-in pattern. A group named ``at`` marks the line to report; otherwise the match's start."""

    regex: "re.Pattern[str]"
    language: str | None = None
    max_hits: int = 50


@dataclass(frozen=True)
class PatternHit:
    """One match: its file and line, that line stripped, and group 1 (the whole match without groups)."""

    file_path: str
    line_number: int
    content: str
    captured: str


@dataclass
class PatternScan:
    """Hits per pattern key, and the keys whose ``max_hits`` was passed, so their counts are floors."""

    hits: Dict[str, List[PatternHit]] = field(default_factory=dict)
    capped: Set[str] = field(default_factory=set)


def index_failed(result: Mapping[str, Any]) -> bool:
    """True for an index run that was refused, failed, or indexed nothing because every file failed."""
    return result.get("status") == "error" or bool(result.get("errors") and not result.get("indexed_files"))


async def _async_client(agent: Any) -> Any:
    await agent._ensure_redis()
    if agent.redis_async_client is None:
        raise CodeIndexError("The code index store is not available")
    return agent.redis_async_client


async def indexed_entries(agent: Any, source_id: str | None) -> AsyncIterator[Dict[str, Any]]:
    """Every file entry of ONE source's index: SCAN for the keys, MGET in batches (#18999)."""
    scope = agent._scope(source_id)
    client = await _async_client(agent)
    keys = await scan_keys(client, f"{scope}file:*")
    for start in range(0, len(keys), REDIS_SCAN_COUNT):
        for raw in await client.mget(keys[start : start + REDIS_SCAN_COUNT]):
            if raw is None:  # expired between the walk and the read
                continue
            try:
                yield json.loads(raw)
            except ValueError as exc:
                logger.error("Skipping a malformed code index entry: %s", exc)


async def delete_matching(agent: Any, pattern: str) -> int:
    """Delete every key matching ``pattern`` in batches; return how many went."""
    client = await _async_client(agent)
    keys = await scan_keys(client, pattern)
    deleted = 0
    for start in range(0, len(keys), REDIS_SCAN_COUNT):
        deleted += await client.delete(*keys[start : start + REDIS_SCAN_COUNT])
    return deleted


async def read_entry(agent: Any, entry: Mapping[str, Any]) -> Tuple[str, str] | None:
    """``(path, content)`` of one indexed file through the agent's read gate; None if it cannot be read."""
    root = entry.get("root_path") or ""
    try:
        return await agent._read_indexed(f"{root}/{entry['file_path']}" if root else entry["file_path"], root)
    except Exception as exc:
        logger.error("Error reading indexed file %s: %s", entry.get("file_path"), exc)
        return None


def _match_file(path: str, content: str, patterns: Mapping[str, ScanPattern], result: PatternScan) -> None:
    """Add one file's matches to ``result``. Matching is over the whole text, so a pattern may span lines."""
    lines, index = content.split("\n"), LineIndex(content)
    for key, pattern in patterns.items():
        if key in result.capped:
            continue
        hits = result.hits[key]
        for match in pattern.regex.finditer(content):
            if len(hits) >= pattern.max_hits:
                result.capped.add(key)
                break
            line = index.line_of(match.start("at") if "at" in pattern.regex.groupindex else match.start())
            captured = match.group(1) if pattern.regex.groups else match.group(0)
            hits.append(PatternHit(path, line, lines[line - 1].strip(), captured))


async def scan_patterns(agent: Any, source_id: str, patterns: Mapping[str, ScanPattern]) -> PatternScan:
    """Match every pattern over ONE source's indexed files, reading each file once."""
    result = PatternScan(hits={key: [] for key in patterns})
    async for entry in indexed_entries(agent, source_id):
        wanted = {k: p for k, p in patterns.items() if p.language in (None, entry.get("language"))}
        read = await read_entry(agent, entry) if wanted else None
        if read is not None:
            await asyncio.to_thread(_match_file, read[0], read[1], wanted, result)
    return result


def _count_lines(content: str, names: Set[str], counts: Counter) -> None:
    for line in content.split("\n"):
        counts.update(names.intersection(_WORD.findall(line)))


async def count_names(agent: Any, source_id: str, names: Set[str]) -> Counter:
    """How many indexed lines hold each name as a whole word: ONE pass over the index for all names."""
    counts: Counter = Counter()
    if not names:
        return counts
    async for entry in indexed_entries(agent, source_id):
        read = await read_entry(agent, entry)
        if read is not None:
            await asyncio.to_thread(_count_lines, read[1], names, counts)
    return counts
