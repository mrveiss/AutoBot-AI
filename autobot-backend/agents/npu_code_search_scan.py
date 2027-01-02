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
import io
import json
import os
import re
import tokenize
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Any, AsyncIterator, Callable, Dict, List, Mapping, Set, Tuple

from agents.npu_code_search_store import (
    INDEX_TO_BE_REBUILT,
    NOT_INDEXED,
    CodeIndexError,
    CodeIndexStale,
    CodeNotIndexed,
    current_record,
    file_key_pattern,
    from_store,
)
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_scan import REDIS_SCAN_COUNT, any_key, scan_keys
from utils.line_index import LineIndex

logger = get_logger(__name__)

#: The answer to a caller who asks for ``search_type="regex"``.
REGEX_NOT_OFFERED = (
    "Regex search is not offered: a typed pattern cannot be given a time limit. Use exact, semantic or element."
)

#: A larger file is left out of an analysis and counted as left out.
MAX_FILE_BYTES = env_int_clamped("AUTOBOT_CODE_ANALYSIS_MAX_FILE_BYTES", 1_000_000, 1_000, 100_000_000)
#: How much of a matched line, and of a match, a hit keeps.
SNIPPET_CHARS = 200
_CAPTURE_CHARS = 2000
#: Index entries hold a file's elements, so they are fetched in smaller batches than keys are walked.
_MGET_BATCH = 100

_WORD = re.compile(r"\w+")
_STRING_STARTS = {getattr(tokenize, name, None) for name in ("FSTRING_START", "TSTRING_START")} - {None}
_STRING_ENDS = {getattr(tokenize, name, None) for name in ("FSTRING_END", "TSTRING_END")} - {None}


@dataclass(frozen=True)
class ScanPattern:
    """One built-in pattern. A group named ``at`` marks the line to report; otherwise the match's start.

    ``code_only`` matches Python with the inner lines of multi-line strings blanked.
    """

    regex: "re.Pattern[str]"
    language: str | Tuple[str, ...] | None = None
    max_hits: int = 50
    code_only: bool = False

    def applies(self, language: str | None) -> bool:
        if self.language is None:
            return True
        return language in ((self.language,) if isinstance(self.language, str) else self.language)


@dataclass(frozen=True)
class PatternHit:
    """One match: its file and line, that line stripped, and group 1 (the whole match without groups)."""

    file_path: str
    line_number: int
    content: str
    captured: str


@dataclass
class FileCounts:
    """What an analysis got to see.

    ``not_read`` could not be opened or have left the index; ``removed`` were deleted since they were listed.
    """

    seen: int = 0
    read: int = 0
    not_read: int = 0
    removed: int = 0
    failed_to_index: int = 0
    left_out_large: int = 0

    def to_dict(self) -> Dict[str, int]:
        return asdict(self)

    def widest(self, other: "FileCounts") -> "FileCounts":
        """The larger of each count, for one answer made from two passes over the same folder."""
        theirs = asdict(other)
        return FileCounts(**{name: max(value, theirs[name]) for name, value in asdict(self).items()})


@dataclass
class PatternScan:
    """Hits per pattern key, and the keys whose ``max_hits`` was passed, so their counts are floors."""

    hits: Dict[str, List[PatternHit]] = field(default_factory=dict)
    capped: Set[str] = field(default_factory=set)
    files: FileCounts = field(default_factory=FileCounts)


def too_large(path: str) -> bool:
    """True for a file above ``MAX_FILE_BYTES``; a file that cannot be stat'ed is left to the read to report."""
    try:
        return os.path.getsize(path) > MAX_FILE_BYTES
    except OSError:
        return False


def index_failed(result: Mapping[str, Any]) -> bool:
    """True for an index run that was refused, failed, or indexed nothing because every file failed."""
    return result.get("status") == "error" or bool(result.get("errors") and not result.get("indexed_files"))


async def _async_client(agent: Any) -> Any:
    await from_store(agent._ensure_redis())
    if agent.redis_async_client is None:
        raise CodeIndexError("The code index store is not available")
    return agent.redis_async_client


async def indexed_entries(agent: Any, source_id: str | None, root: str | None = None) -> AsyncIterator[Dict[str, Any]]:
    """The file entries of ONE source's index, under ``root`` if given: SCAN for keys, MGET in batches (#18999)."""
    scope = agent._scope(source_id)
    client = await _async_client(agent)
    keys = await from_store(scan_keys(client, file_key_pattern(scope, root)))
    batch = min(_MGET_BATCH, REDIS_SCAN_COUNT)
    for start in range(0, len(keys), batch):
        for raw in await from_store(client.mget(keys[start : start + batch])):
            if raw is None:  # expired between the walk and the read
                continue
            try:
                yield json.loads(raw)
            except ValueError as exc:
                logger.error("Skipping a malformed code index entry: %s", exc)


async def require_index(agent: Any, source_id: str | None) -> None:
    """Before "no matches" is answered: the source must hold an index in the current form (#24409)."""
    scope = agent._scope(source_id)
    client = await _async_client(agent)
    if await from_store(any_key(client, file_key_pattern(scope))):
        return
    if await from_store(any_key(client, f"{scope}file:*")):  # entries, all of the older form
        raise CodeIndexStale(INDEX_TO_BE_REBUILT)
    records = await from_store(scan_keys(client, f"{scope}meta:*"))
    if not records:
        raise CodeNotIndexed(NOT_INDEXED)
    for key in records:
        record = await from_store(asyncio.to_thread(current_record, agent.redis_client, key))
        if not record or record.get("indexed_files"):  # of the older form, or its entries are gone
            raise CodeIndexStale(INDEX_TO_BE_REBUILT)


async def searchable_entries(agent: Any, source_id: str | None) -> AsyncIterator[Dict[str, Any]]:
    """``indexed_entries`` for a search: a source with nothing to search fails unless it was indexed."""
    found = False
    async for entry in indexed_entries(agent, source_id):
        found = True
        yield entry
    if not found:
        await require_index(agent, source_id)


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


def _without_long_strings(content: str) -> str:
    """Python source with the lines inside multi-line strings blanked; line numbers stay as they were."""
    blank: Set[int] = set()  # rows wholly inside a string
    tails: Dict[int, int] = {}  # the row a string ends on, and the column it ends at
    opened: List[int] = []  # start rows of open f-strings and t-strings
    try:
        for token in tokenize.generate_tokens(io.StringIO(content).readline):
            if token.type in _STRING_STARTS:
                opened.append(token.start[0])
                continue
            if token.type in _STRING_ENDS and opened:
                first = opened.pop()
            elif token.type == tokenize.STRING:
                first = token.start[0]
            else:
                continue
            last, column = token.end
            if last > first:
                blank.update(range(first + 1, last))
                tails[last] = max(column, tails.get(last, 0))
    except (tokenize.TokenError, SyntaxError, ValueError) as exc:
        logger.debug("Matching a file that does not tokenize as it is: %s", type(exc).__name__)
        return content
    lines = content.split("\n")
    for row, column in tails.items():  # cut once, from the line as written
        lines[row - 1] = lines[row - 1][column:]
    for row in blank:
        lines[row - 1] = ""
    return "\n".join(lines)


def _match_file(path: str, content: str, patterns: Mapping[str, ScanPattern], result: PatternScan) -> None:
    """Add one file's matches to ``result``. Matching is over the whole text, so a pattern may span lines."""
    lines, snippets = content.split("\n"), {}
    texts = {False: (content, LineIndex(content))}
    if any(p.code_only for p in patterns.values()):
        code = _without_long_strings(content)
        texts[True] = (code, LineIndex(code))
    for key, pattern in patterns.items():
        if key in result.capped:
            continue
        hits = result.hits[key]
        text, index = texts[pattern.code_only]
        for match in pattern.regex.finditer(text):
            if len(hits) >= pattern.max_hits:
                result.capped.add(key)
                break
            line = index.line_of(match.start("at") if "at" in pattern.regex.groupindex else match.start())
            if line not in snippets:
                snippets[line] = lines[line - 1].strip()[:SNIPPET_CHARS]
            captured = match.group(1) if pattern.regex.groups else match.group(0)
            hits.append(PatternHit(path, line, snippets[line], captured[:_CAPTURE_CHARS]))


def _path_under(entry: Mapping[str, Any], root: str | None) -> str | None:
    """The file an entry names, if it lies under ``root`` (any file without one); else None."""
    if not entry.get("file_path"):
        return None
    path = os.path.normpath(os.path.join(entry.get("root_path") or "", entry["file_path"]))
    if root is None or path.startswith(root.rstrip(os.sep) + os.sep):
        return path
    return None


def _gone(path: str) -> bool:
    """True for a file that is no longer there; any other trouble is left to the read to report."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


async def _index_marker(agent: Any, source_id: str, root: str | None) -> Mapping[str, Any]:
    """What the last index run of ``root`` recorded; empty without a root or a record."""
    if not root:
        return {}
    key = agent._get_index_key(root, source_id)
    return await from_store(asyncio.to_thread(current_record, agent.redis_client, key))


async def _check_counts(agent: Any, source_id: str, root: str | None, counts: FileCounts) -> None:
    """Complete ``counts`` from the index run's record, and refuse an index that yielded nothing."""
    marker = await _index_marker(agent, source_id, root)
    indexed = int(marker.get("indexed_files") or 0)
    counts.failed_to_index = int(marker.get("failed_files") or 0)
    if indexed and not counts.seen:
        raise CodeIndexError("The code index of this folder is no longer there")
    if counts.not_read and not counts.read:
        raise CodeIndexError("No indexed file could be read")
    counts.not_read += max(indexed - counts.seen, 0)


async def _files_under(
    agent: Any, source_id: str, root: str | None, counts: FileCounts, wanted: Callable[[str | None], bool] | None
) -> AsyncIterator[Tuple[str, str, str | None]]:
    """One pass over the entries under ``root``, each path once."""
    seen: Set[str] = set()
    async for entry in indexed_entries(agent, source_id, root):
        path = _path_under(entry, root)
        if path is None or path in seen:
            continue
        seen.add(path)
        counts.seen += 1
        if await asyncio.to_thread(_gone, path):  # a stat can be slow: never on the event loop
            counts.removed += 1
            continue
        language = entry.get("language")
        if wanted is not None and not wanted(language):
            continue
        if await asyncio.to_thread(too_large, path):
            counts.left_out_large += 1
            continue
        read = await read_entry(agent, entry)
        if read is None:
            counts.not_read += 1
            continue
        counts.read += 1
        yield read[0], read[1], language


async def indexed_files(
    agent: Any,
    source_id: str,
    counts: FileCounts,
    root: str | None = None,
    wanted: Callable[[str | None], bool] | None = None,
) -> AsyncIterator[Tuple[str, str, str | None]]:
    """``(path, content, language)`` of each indexed file under ``root``, counted into ``counts``.

    A folder recorded as indexed whose entries are all gone is indexed again, once.
    """
    root = os.path.realpath(root) if root else None
    before = await _index_marker(agent, source_id, root)  # read before the pass, to know if it was replaced
    for attempt in (1, 2):
        async for found in _files_under(agent, source_id, root, counts, wanted):
            yield found
        if attempt == 2 or counts.seen or not before.get("indexed_files"):
            break
        await agent.index_codebase(root, source_id=source_id, replacing=before.get("timestamp"))
    await _check_counts(agent, source_id, root, counts)


async def scan_patterns(
    agent: Any, source_id: str, patterns: Mapping[str, ScanPattern], *, root: str | None = None
) -> PatternScan:
    """Match every pattern over ONE source's indexed files under ``root``, reading each file once."""
    result = PatternScan(hits={key: [] for key in patterns})

    def _wanted(language: str | None) -> bool:
        return any(p.applies(language) for p in patterns.values())

    async for path, content, language in indexed_files(agent, source_id, result.files, root, _wanted):
        chosen = {k: p for k, p in patterns.items() if p.applies(language)}
        await asyncio.to_thread(_match_file, path, content, chosen, result)
    return result


def _count_lines(content: str, names: Set[str], counts: Counter) -> None:
    for line in content.split("\n"):
        counts.update(names.intersection(_WORD.findall(line)))


async def count_names(agent: Any, source_id: str, names: Set[str], *, root: str | None = None) -> Counter:
    """How many indexed lines hold each name as a whole word: ONE pass over the index for all names."""
    counts: Counter = Counter()
    if not names:
        return counts
    async for _path, content, _language in indexed_files(agent, source_id, FileCounts(), root):
        await asyncio.to_thread(_count_lines, content, names, counts)
    return counts
